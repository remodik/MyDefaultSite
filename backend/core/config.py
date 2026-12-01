"""Environment configuration shared by the API routers."""

import ipaddress
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ENVIRONMENT = os.getenv("ENV", "production").strip().lower()
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
RESEND_API_KEY = os.getenv("RESEND_API_KEY")
EMAIL_FROM = os.getenv("EMAIL_FROM", "dev@remod3.ru")
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "")
FRONTEND_URL = os.getenv("FRONTEND_URL", "https://remod3.ru")
SBP_PHONE = os.getenv("SBP_PHONE", "+70000000000")
SBP_BANK = os.getenv("SBP_BANK", "Тинькофф")
SBP_RECIPIENT = os.getenv("SBP_RECIPIENT", "Получатель не указан")

MAX_AVATAR_FILE_SIZE_BYTES = 5 * 1024 * 1024
AVATAR_IMAGE_SIZE = (256, 256)
AVATARS_DIR = Path(__file__).resolve().parents[2] / "uploads" / "avatars"


def get_license_admin_secret() -> bytes:
    secret = os.getenv("LICENSE_ADMIN_SECRET")
    if not secret or not secret.strip():
        raise RuntimeError("LICENSE_ADMIN_SECRET must be set")
    return secret.encode("utf-8")


_DEVELOPMENT_ORIGINS = ("http://localhost:3000", "http://127.0.0.1:3000", "http://localhost:5173")
_SITE_ORIGINS = ("https://remod3.ru", "https://www.remod3.ru")
ALLOWED_ORIGINS = list(dict.fromkeys([*_SITE_ORIGINS, *(
    origin
    for origin in map(str.strip, os.getenv("CORS_ORIGINS", "").split(","))
    if origin and origin != "*" and origin not in _DEVELOPMENT_ORIGINS
)]))
if ENVIRONMENT == "development" or os.getenv("DEBUG", "").strip().lower() == "true":
    ALLOWED_ORIGINS.extend(_DEVELOPMENT_ORIGINS)

# https://yookassa.ru/developers/using-api/webhooks
_YOOKASSA_NETWORKS = (
    "185.71.76.0/27", "185.71.77.0/27", "77.75.153.0/25", "77.75.156.11/32",
    "77.75.156.35/32", "77.75.154.128/25", "2a02:5180::/32",
)
_yookassa_override = os.getenv("YOOKASSA_WEBHOOK_ALLOWED_IPS", "").strip()
YOOKASSA_WEBHOOK_NETWORKS = tuple(
    ipaddress.ip_network(cidr.strip())
    for cidr in (_yookassa_override.split(",") if _yookassa_override else _YOOKASSA_NETWORKS)
)
