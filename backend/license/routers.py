from __future__ import annotations

import hmac
from datetime import timedelta
from typing import Any

from core.limiter import client_ip as _client_ip
from core.limiter import limiter
from core.time import utc_now
from database import get_session
from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from license.models import License, LicenseLog
from license.schemas import (
    ActivateRequest,
    ActivateResponse,
    CheckRequest,
    CheckResponse,
    ConfirmRequest,
    ConfirmResponse,
    GenerateKeyResponse,
    LicenseListItem,
    LicenseListResponse,
)
from license.utils import (
    dt_to_iso,
    dt_to_ms,
    generate_license_key,
    generate_offline_token,
    signed_response,
)
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

LICENSE_OFFLINE_DAYS = 30

license_router = APIRouter(prefix="/api", tags=["license"])


def _log(
    session: AsyncSession,
    event: str,
    hwid: str,
    key: str,
    ip: str,
) -> None:
    session.add(LicenseLog(
        event=event,
        hwid=hwid,
        key=key,
        ip=ip,
        created_at=utc_now(),
    ))


def _require_admin_secret(request: Request, response: Response, admin_secret: str | None) -> None:
    expected = getattr(request.app.state, "license_admin_secret", None)
    if not expected:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Сервис лицензирования недоступен")
    if not admin_secret or not hmac.compare_digest(admin_secret.encode("utf-8"), expected):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Неверный admin_secret")
    response.headers["Cache-Control"] = "private, no-store"


@license_router.post(
    "/activate",
    response_model=ActivateResponse,
    response_model_exclude_none=True,
    summary="Проверка лицензионного ключа (без записи в БД)",
)
@limiter.limit("5/minute")
async def activate_license(
    request: Request,
    body: ActivateRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ip = _client_ip(request)

    result = await session.execute(
        select(License).where(License.key == body.code)
    )
    lic = result.scalar_one_or_none()

    if lic is None:
        payload = {"success": False, "message": "Неверный ключ"}
        return signed_response(payload)

    if lic.used and lic.hwid != body.hwid:
        payload = {"success": False, "message": "Ключ уже использован"}
        return signed_response(payload)

    _log(session, "activate_check_ok", body.hwid, body.code, ip)
    await session.commit()
    payload = {"success": True, "message": "Ключ принят, требуется подтверждение"}
    return signed_response(payload)


@license_router.post(
    "/confirm",
    response_model=ConfirmResponse,
    response_model_exclude_none=True,
    responses={403: {"description": "Ключ уже использован или лицензия истекла"}},
    summary="Подтверждение активации (запись в БД, идемпотентно)",
)
@limiter.limit("5/minute")
async def confirm_license(
    request: Request,
    body: ConfirmRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ip = _client_ip(request)

    lic = await session.scalar(
        update(License)
        .where(License.key == body.code, License.used.is_(False))
        .values(used=True, hwid=body.hwid)
        .returning(License)
    )
    activated = lic is not None
    if not activated:
        lic = await session.scalar(select(License).where(License.key == body.code))

    if lic is None:
        payload = {"success": False, "message": "Неверный ключ"}
        return signed_response(payload)

    now = utc_now()

    expires_at = lic.expires_at
    if activated:
        if expires_at is None or expires_at <= now:
            expires_at = now + timedelta(days=LICENSE_OFFLINE_DAYS)
        lic.activated_at = now
        lic.expires_at = expires_at
    else:
        if lic.hwid != body.hwid:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Ключ уже использован")
        if expires_at is None or expires_at <= now:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Лицензия истекла")

    expires_ms = dt_to_ms(expires_at)
    offline_token = generate_offline_token(body.hwid, expires_ms, license_key=lic.key)
    lic.offline_token = offline_token

    _log(session, "confirm_ok" if activated else "confirm_repeat", body.hwid, body.code, ip)
    payload = {
        "success": True,
        "message": "Лицензия активирована" if activated else "Лицензия уже активирована",
        "offlineToken": offline_token,
        "expiresAt": expires_ms,
    }
    response = signed_response(payload)
    await session.commit()
    return response


@license_router.post(
    "/check",
    response_model=CheckResponse,
    response_model_exclude_none=True,
    summary="Онлайн-проверка лицензии по HWID",
)
@limiter.limit("5/minute")
async def check_license(
    request: Request,
    body: CheckRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    ip = _client_ip(request)

    result = await session.execute(
        select(License)
        .where(
            License.hwid == body.hwid,
            License.used.is_(True),
        )
        .order_by(License.expires_at.desc())
        .limit(1)
    )
    lic = result.scalars().first()

    now = utc_now()
    valid = bool(
        lic
        and lic.expires_at
        and lic.expires_at > now
    )

    if valid:
        _log(session, "check", body.hwid, lic.key, ip)
        await session.commit()

    payload: dict[str, Any] = {"valid": valid}
    if lic and lic.expires_at is not None:
        payload["expires_at"] = dt_to_iso(lic.expires_at)
    return signed_response(payload)


@license_router.post(
    "/generate_key",
    response_model=GenerateKeyResponse,
    summary="Генерация нового лицензионного ключа",
)
@limiter.limit("10/minute")
async def generate_key(
    request: Request,
    response: Response,
    admin_secret: str | None = Header(None, alias="X-Admin-Secret", description="Секрет администратора"),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _require_admin_secret(request, response, admin_secret)
    for _ in range(10):
        key = generate_license_key()
        session.add(License(key=key, used=False, created_at=utc_now()))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
        else:
            return {"key": key}
    raise HTTPException(status_code=500, detail="Не удалось сгенерировать уникальный ключ")


@license_router.get(
    "/admin/licenses",
    response_model=LicenseListResponse,
    summary="Список всех ключей (только для администратора)",
)
@limiter.limit("30/minute")
async def list_licenses(
    request: Request,
    response: Response,
    admin_secret: str | None = Header(None, alias="X-Admin-Secret", description="Секрет администратора"),
    used: bool | None = Query(None, description="Фильтр: true=использованные, false=свободные"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    _require_admin_secret(request, response, admin_secret)
    filters = () if used is None else (License.used.is_(used),)
    total = await session.scalar(select(func.count()).select_from(License).where(*filters))
    if offset >= total:
        return {"items": [], "total": total}
    result = await session.execute(
        select(License)
        .where(*filters)
        .order_by(License.created_at.desc(), License.id.desc())
        .limit(limit)
        .offset(offset)
    )
    licenses = result.scalars().all()

    items = [
        LicenseListItem(
            id=lic.id,
            key=lic.key,
            used=lic.used,
            hwid=lic.hwid,
            activated_at=dt_to_iso(lic.activated_at),
            expires_at=dt_to_iso(lic.expires_at),
            created_at=dt_to_iso(lic.created_at),
        )
        for lic in licenses
    ]

    return {"items": items, "total": total}
