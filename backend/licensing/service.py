"""Shared query / domain helpers for the licensing subsystem.

Used by both the public client routes (fetch / execute) and the admin routes,
so the effective-file computation and validity rules live in exactly one place.
"""

from __future__ import annotations

from datetime import datetime

from core.time import as_utc, utc_now
from licensing import crypto
from licensing.models import (
    LicAccessLog,
    LicLicense,
    LicModuleOverride,
    LicProject,
    LicProjectFile,
)
from licensing.virtual_package import natural_module_name
from sqlalchemy import SQLColumnExpression, select
from sqlalchemy.ext.asyncio import AsyncSession


async def get_project_by_slug(session: AsyncSession, slug: str) -> LicProject | None:
    result = await session.execute(select(LicProject).where(LicProject.slug == slug))
    return result.scalar_one_or_none()


async def resolve_license(session: AsyncSession, license_key: str) -> LicLicense | None:
    """Look a license up by the SHA-256 of the presented key."""
    key_hash = crypto.hash_license_key(license_key)
    result = await session.execute(select(LicLicense).where(LicLicense.key_hash == key_hash))
    return result.scalar_one_or_none()


def validity_reason(
    license_row: LicLicense,
    *,
    now: datetime,
    fingerprint: str | None,
) -> str | None:
    """Return a denial reason string, or ``None`` if the license may be served.

    ``unlocked`` skips expiry; an existing hardware binding still applies.
    """
    if license_row.hardware_fingerprint and license_row.hardware_fingerprint != fingerprint:
        return "fingerprint_mismatch"
    if license_row.status == "unlocked":
        return None
    if license_row.status == "revoked":
        return "revoked"
    if license_row.status == "suspended":
        return "suspended"
    if license_row.status != "active":
        return "inactive"
    if license_row.expires_at is not None and as_utc(license_row.expires_at) <= as_utc(now):
        return "expired"
    return None


async def get_all_project_files(session: AsyncSession, project_id: int) -> list[LicProjectFile]:
    result = await session.execute(
        select(LicProjectFile)
        .where(LicProjectFile.project_id == project_id)
        .order_by(LicProjectFile.relative_path)
    )
    return list(result.scalars().all())


def effective_file_filters(license_id: int | SQLColumnExpression[int], project_id: int | SQLColumnExpression[int]):
    disabled = (
        select(LicModuleOverride.id)
        .where(
            LicModuleOverride.license_id == license_id,
            LicModuleOverride.project_file_id == LicProjectFile.id,
            LicModuleOverride.is_enabled.is_(False),
        )
        .correlate_except(LicModuleOverride)
        .exists()
    )
    return (
        LicProjectFile.project_id == project_id,
        LicProjectFile.is_enabled.is_(True),
        ~disabled,
    )


async def get_effective_files(
    session: AsyncSession, license_row: LicLicense
) -> list[LicProjectFile]:
    """Files this specific license may receive/execute.

    Final set = (file enabled globally) AND (not disabled by a per-license
    override).
    """
    query = (
        select(LicProjectFile)
        .where(*effective_file_filters(license_row.id, license_row.project_id))
        .order_by(LicProjectFile.relative_path)
    )
    return list((await session.scalars(query)).all())


def decrypt_sources(files: list[LicProjectFile]) -> dict[str, str]:
    """Decrypt a list of files into ``{relative_path: source}``."""
    return {f.relative_path: crypto.decrypt_at_rest(f.content_enc) for f in files}


def module_path_map(files: list[LicProjectFile]) -> dict[str, str]:
    """Map dotted module path -> relative_path for the given files.

    ``economy/core.py`` -> ``economy.core``; ``economy/__init__.py`` ->
    ``economy``. Used to tell "module disabled for this license" apart from
    "module does not exist".
    """
    out: dict[str, str] = {}
    for f in files:
        try:
            dotted, _ = natural_module_name(f.relative_path)
        except ValueError:
            continue
        if dotted:
            out[dotted] = f.relative_path
    return out


async def log_access(
    session: AsyncSession,
    *,
    success: bool,
    reason: str | None,
    license_id: int | None = None,
    project_file_id: int | None = None,
    attempted_key_last4: str | None = None,
    mode: str | None = None,
    entrypoint: str | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
    hardware_fingerprint: str | None = None,
) -> None:
    session.add(
        LicAccessLog(
            license_id=license_id,
            project_file_id=project_file_id,
            attempted_key_last4=attempted_key_last4,
            mode=mode,
            entrypoint=entrypoint,
            requested_at=utc_now(),
            ip_address=ip_address,
            user_agent=(user_agent or "")[:256] or None,
            hardware_fingerprint=hardware_fingerprint,
            success=success,
            reason=reason,
        )
    )
