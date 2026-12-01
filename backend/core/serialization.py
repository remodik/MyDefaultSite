from datetime import datetime

from core.time import as_utc


def utc_iso_string(dt: datetime | None) -> str | None:
    return as_utc(dt).replace(tzinfo=None).isoformat() if dt else None
