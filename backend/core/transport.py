"""Use the socket peer to verify the origin of forwarded request metadata."""

import ipaddress
import os
import re
from functools import lru_cache

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse

_HOST = re.compile(r"(\[[0-9a-f:.]+\]|[a-z0-9.-]+)(?::([0-9]{1,5}))?", re.IGNORECASE | re.ASCII)
_DEFAULT_HOSTS = {"remod3.ru", "www.remod3.ru", "licensing.remod3.ru", "localhost", "127.0.0.1", "[::1]"}


@lru_cache(maxsize=8)
def _trusted_networks(config: str) -> tuple:
    if not config.strip():
        return ()
    networks = []
    for entry in config.split(","):
        try:
            network = ipaddress.ip_network(entry.strip())
            if network.prefixlen == 0:
                raise ValueError("the network would trust all peers")
        except ValueError as exc:
            raise RuntimeError(f"Invalid TRUSTED_PROXIES entry {entry.strip()!r}: {exc}") from exc
        networks.append(network)
    return tuple(networks)


def trusted_proxy_networks() -> tuple:
    return _trusted_networks(os.getenv("TRUSTED_PROXIES", ""))


def _address(value: str):
    if "%" in value:
        raise ValueError("Scoped IP address")
    address = ipaddress.ip_address(value)
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _peer(scope):
    client = scope.get("client")
    if not client or client[1] == 0:
        # A proxy middleware has already replaced the socket peer.
        return None
    try:
        return _address(client[0])
    except ValueError:
        return None


def verified_client_ip(scope, headers: Headers):
    peer = _peer(scope)
    if peer is None:
        return None
    trusted = trusted_proxy_networks()
    if not any(peer in network for network in trusted):
        return peer
    try:
        forwarded = ",".join(headers.getlist("X-Forwarded-For"))
        for value in reversed(forwarded.split(",")):
            address = _address(value.strip())
            if not any(address in network for network in trusted):
                return address
    except ValueError:
        pass
    return None


def client_rate_key(scope, headers: Headers) -> str:
    return str(verified_client_ip(scope, headers) or _peer(scope) or "unknown")


def _hostname(value: str) -> str | None:
    match = _HOST.fullmatch(value)
    if match is None or (match[2] is not None and not 1 <= int(match[2]) <= 65535):
        return None
    return match[1].lower()


def allowed_hosts() -> set[str]:
    hosts = set(_DEFAULT_HOSTS)
    for entry in os.getenv("ALLOWED_HOSTS", "").split(","):
        host = entry.strip().lower()
        if host:
            if _hostname(host) != host:
                raise RuntimeError(f"Invalid ALLOWED_HOSTS entry {host!r}: expected a hostname without a port")
            hosts.add(host)
    return hosts


class PerimeterMiddleware:
    def __init__(self, app, *, hosts: set[str]):
        self.app = app
        self.hosts = hosts

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        hosts = headers.getlist("Host")
        if len(hosts) != 1 or _hostname(hosts[0]) not in self.hosts:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await PlainTextResponse("Invalid Host header", status_code=400)(scope, receive, send)
            return

        peer = _peer(scope)
        proto = headers.getlist("X-Forwarded-Proto")
        if peer is not None and any(peer in network for network in trusted_proxy_networks()):
            if proto in (["http"], ["https"]):
                schemes = {"http": "ws", "https": "wss"} if scope["type"] == "websocket" else {}
                scope = {**scope, "scheme": schemes.get(proto[0], proto[0])}

        async def security_headers(message):
            if message["type"] == "http.response.start":
                response = MutableHeaders(scope=message)
                response.setdefault("X-Content-Type-Options", "nosniff")
                response.setdefault("Referrer-Policy", "no-referrer")
                if scope["path"].startswith("/uploads/avatars/"):
                    response.setdefault("Content-Security-Policy", "default-src 'none'; sandbox")
            await send(message)

        await self.app(scope, receive, security_headers)
