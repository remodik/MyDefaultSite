from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import os
import secrets
import string
from datetime import datetime

from core.serialization import utc_iso_string
from core.time import as_utc


def _get_secret() -> bytes:
    secret = os.getenv("LICENSE_SECRET", "")
    if not secret:
        raise RuntimeError(
            "LICENSE_SECRET не задан в переменных окружения. "
            "Добавьте его в .env файл."
        )
    return secret.encode("utf-8")


_KEY_ALPHABET = string.ascii_uppercase + string.digits


def generate_license_key() -> str:
    def segment() -> str:
        return "".join(secrets.choice(_KEY_ALPHABET) for _ in range(4))

    return f"{segment()}-{segment()}-{segment()}"


def hmac_sha256_hex(data: str) -> str:
    return hmac.new(
        _get_secret(),
        data.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def generate_offline_token(hwid: str, expires_at_ms: int, *, license_key: str) -> str:
    claims = _gson_str({"hwid": hwid, "expiresAt": expires_at_ms, "licenseKey": license_key})
    encoded = base64.urlsafe_b64encode(claims.encode("utf-8")).decode("ascii").rstrip("=")
    return "v2." + hmac_sha256_hex(f"license-offline:v2:{encoded}")


def verify_offline_token(hwid: str, expires_at_ms: int, token: str, *, license_key: str) -> bool:
    expected = generate_offline_token(hwid, expires_at_ms, license_key=license_key)
    return token.isascii() and hmac.compare_digest(expected, token)


def _gson_str(v: object) -> str:
    if isinstance(v, float):
        if not math.isfinite(v):
            raise ValueError("Non-finite floats cannot be signed")
        if v.is_integer():
            return str(int(v))
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def sign_response(payload: dict) -> str:
    return hmac_sha256_hex(_gson_str({key: value for key, value in payload.items() if key != "sign"}))


def signed_response(payload: dict) -> dict:
    versioned = {**payload, "signature_version": 2}
    return {**versioned, "sign": sign_response(versioned)}


def dt_to_iso(dt: datetime | None) -> str | None:
    return utc_iso_string(dt)


def dt_to_ms(dt: datetime | None) -> int | None:
    if dt is None:
        return None
    return int(as_utc(dt).timestamp() * 1000)
