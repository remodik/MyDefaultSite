"""Thin async HTTP client with retry + exponential backoff.

Retries transient failures (network errors, timeouts, 5xx, 429) but never
retries a definitive 403 denial. Network exhaustion surfaces as
``ServerUnavailable`` so callers can decide whether the module is critical.
"""

from __future__ import annotations

import asyncio
import httpx
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

from .exceptions import InvalidServerResponse, LicenseError, ServerUnavailable

_USER_AGENT = "licensed_loader/1.0"
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1"}
_MAX_RETRY_DELAY = 30.0


def validate_server_url(base_url: str, *, allow_insecure: bool = False) -> None:
    error = "Licensing server URL must be absolute and contain no credentials, query, or fragment"
    if not isinstance(base_url, str) or any(
        char.isspace() or not char.isprintable() or char in '\\?#"<>' for char in base_url
    ):
        raise ValueError(error)
    try:
        url = urlsplit(base_url)
        port = url.port
    except ValueError:
        raise ValueError(error) from None
    if url.hostname is None or url.username is not None or port == 0:
        raise ValueError(error)
    if url.scheme == "https":
        return
    if url.scheme != "http" or (url.hostname not in _LOOPBACK_HOSTS and allow_insecure is not True):
        raise ValueError("Licensing server URL requires HTTPS unless it is loopback or allow_insecure=True")


def validate_options(base_url: str, *, verify_ssl: bool, allow_insecure: bool, retries: int) -> None:
    validate_server_url(base_url, allow_insecure=allow_insecure)
    if verify_ssl is not True and not (verify_ssl is False and allow_insecure is True):
        raise ValueError("Disabling TLS verification requires allow_insecure=True")
    if type(retries) is not int or retries < 0:
        raise ValueError("retries must be a non-negative integer")


def new_client(base_url: str, *, timeout: float, verify_ssl: bool) -> httpx.AsyncClient:
    url = urlsplit(base_url)
    local_http = url.scheme == "http" and url.hostname in _LOOPBACK_HOSTS
    return httpx.AsyncClient(timeout=timeout, verify=verify_ssl, trust_env=not local_http)


def _retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    value = value.strip()
    if value.isascii() and value.isdecimal():
        return min(float(value), _MAX_RETRY_DELAY)
    try:
        retry_at = parsedate_to_datetime(value)
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        remaining = (retry_at - datetime.now(timezone.utc)).total_seconds()
        return min(max(remaining, 0), _MAX_RETRY_DELAY)
    except (TypeError, ValueError, OverflowError):
        return None


async def post_json(
    base_url: str,
    path: str,
    payload: dict[str, Any],
    *,
    timeout: float = 10.0,
    retries: int = 3,
    backoff_base: float = 0.5,
    verify_ssl: bool = True,
    allow_insecure: bool = False,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    validate_options(base_url, verify_ssl=verify_ssl, allow_insecure=allow_insecure, retries=retries)
    if not path.startswith("/") or path.startswith("//"):
        raise ValueError("Licensing API path must start with a single slash")
    url = base_url.rstrip("/") + path
    if client is None:
        async with new_client(base_url, timeout=timeout, verify_ssl=verify_ssl) as owned_client:
            return await _post(owned_client, url, payload, retries, backoff_base)
    return await _post(client, url, payload, retries, backoff_base)


async def _post(
    client: httpx.AsyncClient, url: str, payload: dict[str, Any], retries: int, backoff_base: float,
) -> dict[str, Any]:
    last_exc: Exception | None = None
    delay = backoff_base
    for attempt in range(retries + 1):
        retry_after = None
        try:
            resp = await client.post(url, json=payload, headers={"User-Agent": _USER_AGENT}, follow_redirects=False)
        except httpx.TransportError as exc:
            last_exc = exc
        else:
            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise InvalidServerResponse("Licensing server returned invalid JSON") from exc
                if not isinstance(data, dict):
                    raise InvalidServerResponse("Licensing server JSON must be an object")
                return data
            if resp.status_code == 403:
                raise LicenseError("Access denied by licensing server")
            if resp.status_code in (429, 500, 502, 503, 504):
                last_exc = ServerUnavailable(f"HTTP {resp.status_code}")
                if resp.status_code == 429:
                    retry_after = _retry_after(resp.headers.get("Retry-After"))
            else:
                raise ServerUnavailable(f"Unexpected HTTP {resp.status_code}")

        if attempt < retries:
            await asyncio.sleep(retry_after if retry_after is not None else min(delay, _MAX_RETRY_DELAY))
            delay = min(delay * 2, _MAX_RETRY_DELAY)

    raise ServerUnavailable(f"Licensing server unreachable after {retries + 1} attempts") from last_exc
