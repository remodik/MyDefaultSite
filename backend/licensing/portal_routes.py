"""Self-service portal for licence holders (the client's own cabinet).

The client signs in with the **license key they already have** — the same
credential their bot uses — and sees the projects tied to them, each with its
status, its price, and (once the owner has confirmed payment and unlocked it)
the sources to browse and download.

Flow, end to end:

1. Owner sets a price on a license      → ``payment_status = "unpaid"``
2. Client pays out of band, presses     → ``payment_status = "pending"``
   "I paid" here                           + webhook alert to the owner
3. Owner verifies the money arrived and  → ``payment_status = "paid"``
   confirms in the admin panel             + ``status = "unlocked"``
4. Client can now read/download the code from this portal.

Unlike the bot-facing API in :mod:`licensing.client_routes`, denials here are
*explanatory* rather than deliberately vague: this is the client's own
cabinet, reached with their own key, so telling them "pay first" is the point.
The anti-enumeration rule still applies — a license belonging to someone else
is reported as 404, never 403.

Note that "paid" is an assertion by the owner, not a payment-gateway fact:
nothing here touches money. Confirming is a manual, human step.
"""

from __future__ import annotations

import io
import zipfile
from contextlib import suppress
from pathlib import Path
from typing import Any

from core.limiter import client_ip as _client_ip
from core.limiter import limiter
from core.security import (
    COOKIE_OPTIONS,
    PORTAL_SESSION_COOKIE,
    cookie_or_bearer,
    revoke_session,
)
from core.time import utc_now
from database import get_session
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse
from jwt import InvalidTokenError
from licensing import crypto, security, service
from licensing.deps import (
    PORTAL_TOKEN_TTL_HOURS,
    create_portal_token,
    get_current_portal_client,
    portal_session_claims,
    require_active_portal_client,
)
from licensing.models import LicClient, LicLicense, LicProject, LicProjectFile
from licensing.paths import normalize_project_path
from licensing.schemas import (
    PortalLoginRequest,
    PortalPaymentClaim,
    dt_iso,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

portal_router = APIRouter(prefix="/api/v1/licensing/portal", tags=["licensing-portal"])

_STATIC_DIR = Path(__file__).resolve().parent / "static"

DOWNLOADABLE_STATUSES = ("unlocked",)

_PAYWALL_MESSAGE = (
    "Исходники станут доступны после того, как владелец подтвердит оплату."
)


# --------------------------------------------------------------------------- #
# Login
# --------------------------------------------------------------------------- #
@portal_router.post("/login")
@limiter.limit("10/minute")
async def portal_login(
    request: Request,
    response: Response,
    body: PortalLoginRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Exchange a license key for a portal session token.

    Rate-limited per IP: the key is the only credential, so this endpoint is
    the one place where guessing keys would be attempted.
    """
    ip = _client_ip(request)
    ua = request.headers.get("User-Agent", "")

    license_row = await service.resolve_license(session, body.license_key)
    if license_row is None:
        await service.log_access(
            session,
            success=False,
            reason="portal_key_not_found",
            attempted_key_last4=body.license_key[-4:],
            mode="portal",
            ip_address=ip,
            user_agent=ua,
        )
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Неверный лицензионный ключ"
        )

    client = await session.get(LicClient, license_row.client_id)
    if client is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Неверный лицензионный ключ"
        )
    require_active_portal_client(client)

    await service.log_access(
        session,
        success=True,
        reason="portal_login",
        license_id=license_row.id,
        mode="portal",
        ip_address=ip,
        user_agent=ua,
    )
    await session.commit()

    response.set_cookie(PORTAL_SESSION_COOKIE, create_portal_token(client.id, client.token_version),
                        max_age=PORTAL_TOKEN_TTL_HOURS * 3600, **COOKIE_OPTIONS)
    return {
        "client_id": client.id,
        "client_name": client.name,
        "expires_in": PORTAL_TOKEN_TTL_HOURS * 3600,
    }


@portal_router.post("/logout", status_code=204)
async def portal_logout(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    token = cookie_or_bearer(request, PORTAL_SESSION_COOKIE)
    with suppress(InvalidTokenError):
        claims = portal_session_claims(token)
        await revoke_session(session, token, int(claims["exp"]))
    response = Response(status_code=204)
    if PORTAL_SESSION_COOKIE in request.cookies:
        response.delete_cookie(PORTAL_SESSION_COOKIE, **COOKIE_OPTIONS)
    return response


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
async def _owned_license(
    session: AsyncSession, client: LicClient, license_id: int
) -> LicLicense:
    """Fetch a license, ensuring it belongs to the signed-in client.

    Someone else's license id is reported as *not found*, so the portal can't
    be used to enumerate which licenses exist.
    """
    lic = await session.get(LicLicense, license_id)
    if lic is None or lic.client_id != client.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Лицензия не найдена")
    return lic


def _require_downloadable(lic: LicLicense) -> None:
    if lic.mode != "local":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Лицензия не разрешает скачивание исходников")
    if lic.status not in DOWNLOADABLE_STATUSES:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=_PAYWALL_MESSAGE)


def _portal_license_query():
    module_count = (
        select(func.count(LicProjectFile.id))
        .where(*service.effective_file_filters(LicLicense.id, LicLicense.project_id))
        .correlate(LicLicense)
        .scalar_subquery()
    )
    return select(LicLicense, LicProject.name, LicProject.slug, module_count).outerjoin(
        LicProject, LicProject.id == LicLicense.project_id
    )


def _portal_license_dict(
    lic: LicLicense, project_name: str | None, project_slug: str | None, module_count: int,
) -> dict[str, Any]:
    return {
        "id": lic.id,
        "project_name": project_name if project_name is not None else "—",
        "project_slug": project_slug if project_slug is not None else "—",
        "key_last4": lic.key_last4,
        "status": lic.status,
        "mode": lic.mode,
        "plan": lic.plan,
        "expires_at": dt_iso(lic.expires_at),
        "created_at": dt_iso(lic.created_at),
        "price_amount": lic.price_amount,
        "price_currency": lic.price_currency,
        "payment_status": lic.payment_status,
        "payment_instructions": lic.payment_instructions,
        "payment_claimed_at": dt_iso(lic.payment_claimed_at),
        "paid_at": dt_iso(lic.paid_at),
        "can_download": lic.mode == "local" and lic.status in DOWNLOADABLE_STATUSES,
        "module_count": module_count,
    }


# --------------------------------------------------------------------------- #
# Cabinet
# --------------------------------------------------------------------------- #
@portal_router.get("/me")
async def portal_me(
    client: LicClient = Depends(get_current_portal_client),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Everything tied to this client: their projects and each one's state."""
    licenses = await session.execute(
        _portal_license_query()
        .where(LicLicense.client_id == client.id)
        .order_by(LicLicense.created_at.desc())
    )

    return {
        "client_id": client.id,
        "client_name": client.name,
        "contact": client.contact,
        "licenses": [_portal_license_dict(*row) for row in licenses],
    }


@portal_router.post("/licenses/{license_id}/claim-payment")
@limiter.limit("10/minute")
async def claim_payment(
    request: Request,
    license_id: int,
    body: PortalPaymentClaim,
    client: LicClient = Depends(get_current_portal_client),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Client reports that they have paid; the owner gets pinged to verify.

    This only moves the license to ``pending``. It grants nothing — the money
    still has to be checked by a human.
    """
    lic = await _owned_license(session, client, license_id)

    if lic.price_amount is None:
        raise HTTPException(status_code=409, detail="Для этой лицензии не назначена цена")
    if lic.payment_status == "paid":
        raise HTTPException(status_code=409, detail="Оплата уже подтверждена")

    already_pending = lic.payment_status == "pending"
    lic.payment_status = "pending"
    lic.payment_claimed_at = utc_now()
    updated = (await session.execute(_portal_license_query().where(LicLicense.id == lic.id))).one()
    payload = _portal_license_dict(*updated)
    await session.commit()

    if not already_pending:
        note = f"\nКомментарий клиента: {body.note}" if body.note else ""
        await security.send_alert(
            f"💰 Клиент сообщил об оплате\n"
            f"Клиент: **{client.name}** (#{client.id})\n"
            f"Проект: **{payload['project_name']}** "
            f"(лицензия #{lic.id}, …{lic.key_last4})\n"
            f"Сумма: **{lic.price_amount} {lic.price_currency}**{note}\n"
            f"Проверьте поступление и подтвердите в админке → Лицензии."
        )

    return payload


# --------------------------------------------------------------------------- #
# Sources (unlocked licenses only)
# --------------------------------------------------------------------------- #
@portal_router.get("/licenses/{license_id}/files")
async def list_files(
    license_id: int,
    client: LicClient = Depends(get_current_portal_client),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    """The files this license actually includes (metadata only, no source)."""
    lic = await _owned_license(session, client, license_id)
    _require_downloadable(lic)

    return [
        {
            "id": f.id,
            "relative_path": f.relative_path,
            "checksum": f.checksum,
            "version": f.version,
            "updated_at": dt_iso(f.updated_at),
            "content": None,
        }
        for f in await service.get_effective_files(session, lic)
    ]


@portal_router.get("/licenses/{license_id}/files/{file_id}")
async def read_file(
    license_id: int,
    file_id: int,
    client: LicClient = Depends(get_current_portal_client),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Decrypted source of one file, for viewing in the browser."""
    lic = await _owned_license(session, client, license_id)
    _require_downloadable(lic)

    effective = {f.id: f for f in await service.get_effective_files(session, lic)}
    f: LicProjectFile | None = effective.get(file_id)
    if f is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Файл не найден")

    return {
        "id": f.id,
        "relative_path": f.relative_path,
        "checksum": f.checksum,
        "version": f.version,
        "updated_at": dt_iso(f.updated_at),
        "content": crypto.decrypt_at_rest(f.content_enc),
    }


@portal_router.get("/licenses/{license_id}/download")
async def download_project(
    license_id: int,
    client: LicClient = Depends(get_current_portal_client),
    session: AsyncSession = Depends(get_session),
) -> Response:
    """The whole project as a plain ZIP — the client owns this code now."""
    lic = await _owned_license(session, client, license_id)
    _require_downloadable(lic)

    project = await session.get(LicProject, lic.project_id)
    files = await service.get_effective_files(session, lic)
    if not files:
        raise HTTPException(status_code=404, detail="В проекте нет доступных файлов")

    try:
        paths = [normalize_project_path(file.relative_path) for file in files]
    except ValueError as exc:
        raise HTTPException(status_code=409, detail="Недопустимый путь файла проекта") from exc
    if len(set(paths)) != len(paths):
        raise HTTPException(status_code=409, detail="В проекте есть совпадающие пути файлов")

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, file in zip(paths, files, strict=True):
            archive.writestr(path, crypto.decrypt_at_rest(file.content_enc))

    slug = project.slug if project else f"project-{lic.project_id}"
    return Response(
        content=buffer.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{slug}.zip"'},
    )


# --------------------------------------------------------------------------- #
# Portal page (self-contained HTML)
# --------------------------------------------------------------------------- #
portal_ui_router = APIRouter(tags=["licensing-portal-ui"])


@portal_ui_router.get("/licensing/portal", response_class=HTMLResponse, include_in_schema=False)
async def portal_page() -> HTMLResponse:
    html_path = _STATIC_DIR / "portal.html"
    if not html_path.exists():
        raise HTTPException(status_code=404, detail="Portal not built")
    return HTMLResponse(html_path.read_text(encoding="utf-8"))
