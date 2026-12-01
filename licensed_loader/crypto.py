"""Client-side decryption of the Mode A project archive.

This mirrors the server's ``licensing.crypto`` transport derivation exactly —
the two must stay in sync. The key is derived from the license key the client
already holds, using HKDF-SHA256 with the per-response salt returned by the
server. The salt is public by design; the license key is the shared secret.
"""

from __future__ import annotations

import base64
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .exceptions import DecryptionError

# --- shared contract with the server (licensing/crypto.py) ---
TRANSPORT_INFO_PREFIX = b"licensed-loader.transport.v1:"
KEY_LEN = 32
NONCE_LEN = 12
MIN_SALT_LEN = 16


def _decode_field(envelope: dict, field: str) -> bytes:
    value = envelope.get(field)
    if not isinstance(value, str):
        raise DecryptionError(f"Archive field {field!r} must be a Base64 string")
    try:
        return base64.b64decode(value.encode("ascii"), validate=True)
    except ValueError as exc:
        raise DecryptionError(f"Invalid Base64 in archive field {field!r}") from exc


def derive_transport_key(license_key: str, salt: bytes, project_slug: str) -> bytes:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=KEY_LEN,
        salt=salt,
        info=TRANSPORT_INFO_PREFIX + project_slug.encode("utf-8"),
    )
    return hkdf.derive(license_key.encode("utf-8"))


def decrypt_archive(envelope: dict, license_key: str, project_slug: str) -> bytes:
    """Decrypt the ``archive`` envelope returned by ``/api/v1/project/fetch``."""
    if not isinstance(envelope, dict):
        raise DecryptionError("Archive envelope must be an object")
    salt = _decode_field(envelope, "salt")
    nonce = _decode_field(envelope, "nonce")
    if len(nonce) != NONCE_LEN:
        raise DecryptionError("Archive nonce must be exactly 12 bytes")
    if len(salt) < MIN_SALT_LEN:
        raise DecryptionError("Archive salt must be at least 16 bytes")
    ct = _decode_field(envelope, "ciphertext")

    key = derive_transport_key(license_key, salt, project_slug)
    try:
        return AESGCM(key).decrypt(nonce, ct, project_slug.encode("utf-8"))
    except (InvalidTag, ValueError, OverflowError) as exc:
        raise DecryptionError(
            "Could not decrypt project archive (wrong license key or corrupt data)"
        ) from exc
