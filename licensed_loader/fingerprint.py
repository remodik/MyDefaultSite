"""Hash a stable machine identifier for license binding."""

from __future__ import annotations

import hashlib
import os
import platform
import re
import subprocess
import uuid
from pathlib import Path

from .exceptions import LicensedLoaderError

_MACHINE_ID_PATHS = (Path("/etc/machine-id"), Path("/var/lib/dbus/machine-id"))


def _read_machine_id(path: Path) -> str | None:
    try:
        value = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return None
    return value if value and value not in {"uninitialized", "0" * 32} else None


def _windows_machine_id() -> str | None:
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
            0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY,
        ) as key:
            value, _ = winreg.QueryValueEx(key, "MachineGuid")
    except OSError:
        return None
    return value.strip() if isinstance(value, str) else None


def _macos_machine_id() -> str | None:
    try:
        output = subprocess.check_output(
            ["/usr/sbin/ioreg", "-rd1", "-c", "IOPlatformExpertDevice"],
            text=True, timeout=2, stderr=subprocess.DEVNULL,
        )
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return None
    match = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', output)
    return match[1] if match else None


def _machine_id() -> str | None:
    configured = os.getenv("LICENSE_MACHINE_ID", "").strip()
    if configured:
        return configured
    configured_file = os.getenv("LICENSE_MACHINE_ID_FILE", "").strip()
    if configured_file:
        value = _read_machine_id(Path(configured_file))
        if value is None:
            raise LicensedLoaderError("LICENSE_MACHINE_ID_FILE must contain a stable identifier")
        return value

    system = platform.system()
    if system == "Windows":
        return _windows_machine_id()
    if system == "Darwin":
        return _macos_machine_id()
    for path in _MACHINE_ID_PATHS:
        value = _read_machine_id(path)
        if value:
            return value
    return None


def hardware_fingerprint() -> str:
    machine_id = _machine_id()
    if machine_id:
        identity = f"machine-id:{machine_id}"
    else:
        node = uuid.getnode()
        if not 0 < node < (1 << 48) or (node >> 40) & 1:
            raise LicensedLoaderError("No stable machine identifier found. Set LICENSE_MACHINE_ID.")
        identity = f"mac:{node:012x}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
