from __future__ import annotations

import asyncio
import hmac
import io
import logging
import os
import re
import uuid
from datetime import timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, BinaryIO

from automute.models import AutoMuteLog, AutoMutePurchase
from automute.schemas import (
    AdminAutoMutePurchaseResponse,
    AutoMuteLogsListResponse,
    ModLogSubmitRequest,
    ModLogSubmitResponse,
    SubscribeRequest,
    SubscribeResponse,
    SubscriptionStatusResponse,
)
from automute.utils import PLAN_DAYS, PLAN_PRICES
from core.limiter import limiter
from core.security import get_current_admin, get_current_user_model
from core.time import utc_now
from database import User, get_session
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from image_uploads import IMAGE_UPLOAD_OPENAPI, image_upload, verified_image
from license.models import License
from license.utils import (
    dt_to_iso,
    generate_license_key,
    hmac_sha256_hex,
    sign_response,
    signed_response,
)
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)
automute_router = APIRouter(prefix="/api/automute", tags=["automute"])

BACKEND_DIR = Path(__file__).resolve().parents[1]
SCREENSHOTS_DIR = BACKEND_DIR / "data" / "automute_screenshots"
LEGACY_SCREENSHOTS_DIR = BACKEND_DIR.parent / "uploads" / "automute_screenshots"
LEGACY_SCREENSHOT_PREFIX = "/uploads/automute_screenshots/"
SCREENSHOT_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}

MAX_SCREENSHOT_BYTES = 4 * 1024 * 1024


def _screenshot_url(log_id: int) -> str:
    return f"/api/automute/log/{log_id}/screenshot"


def _prepare_screenshot(file: BinaryIO) -> Image.Image:
    with verified_image(file) as source:
        mode = "RGBA" if "A" in source.getbands() or "transparency" in source.info else "RGB"
        image = source.convert(mode)
    image.info.clear()
    return image


def _save_screenshot(file: BinaryIO, log_id: int) -> None:
    image = _prepare_screenshot(file)
    SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    with NamedTemporaryFile(dir=SCREENSHOTS_DIR, delete=False) as temporary:
        path = Path(temporary.name)
        try:
            image.save(temporary, format="PNG")
            temporary.close()
            path.replace(SCREENSHOTS_DIR / f"{log_id}.png")
        finally:
            path.unlink(missing_ok=True)


def _safe_screenshot_path(root: Path, relative: Path) -> str:
    try:
        base = os.path.realpath(root)
        path = os.path.join(base, relative)
        resolved = os.path.realpath(path)
        if not resolved.startswith(base + os.sep) or resolved != path or not os.path.isfile(resolved):
            raise HTTPException(status_code=404, detail="Скриншот не найден")
        return resolved
    except (OSError, RuntimeError, ValueError):
        pass
    raise HTTPException(status_code=404, detail="Скриншот не найден")


def _read_legacy_screenshot(log_id: int, relative: str) -> bytes:
    path = Path(relative)
    if len(path.parts) not in (1, 2) or not re.fullmatch(rf"{log_id}_[0-9a-f]{{8}}\.png", path.name):
        raise HTTPException(status_code=404, detail="Скриншот не найден")
    path = _safe_screenshot_path(LEGACY_SCREENSHOTS_DIR, path)
    try:
        with open(path, "rb") as file:
            if os.fstat(file.fileno()).st_size > MAX_SCREENSHOT_BYTES:
                raise HTTPException(status_code=413, detail="Файл слишком большой")
            image = _prepare_screenshot(file)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Скриншот не найден") from None
    with io.BytesIO() as output:
        image.save(output, format="PNG")
        return output.getvalue()


def _purchase_to_dict(p: AutoMutePurchase) -> dict[str, Any]:
    return {
        "id": p.id,
        "user_id": p.user_id,
        "plan": p.plan,
        "amount": int(p.amount),
        "status": p.status,
        "sbp_comment": p.sbp_comment,
        "yookassa_payment_id": p.yookassa_payment_id,
        "created_at": dt_to_iso(p.created_at),
        "completed_at": dt_to_iso(p.completed_at),
    }


def _verify_mod_signature(payload: dict[str, Any], received_sign: str) -> bool:
    return received_sign.isascii() and hmac.compare_digest(sign_response(payload), received_sign)


def attach_routes(app) -> None:

    @automute_router.post(
        "/subscribe",
        response_model=SubscribeResponse,
        summary="Оформить подписку на AutoMute (создаёт pending-покупку)",
    )
    async def _subscribe(
        body: SubscribeRequest,
        current_user: User = Depends(get_current_user_model),
        session: AsyncSession = Depends(get_session),
    ) -> dict[str, Any]:
        from payments import create_payment as yookassa_create_payment

        plan = body.plan
        amount = PLAN_PRICES[plan]

        existing = await session.execute(
            select(AutoMutePurchase).where(
                AutoMutePurchase.user_id == current_user.id,
                AutoMutePurchase.status == "pending",
            )
        )
        if existing.scalar_one_or_none():
            raise HTTPException(
                status_code=400,
                detail="У вас уже есть ожидающая подтверждения покупка",
            )

        frontend_url = os.getenv("FRONTEND_URL", "https://remod3.ru")

        purchase = AutoMutePurchase(
            id=str(uuid.uuid4()),
            user_id=current_user.id,
            plan=plan,
            amount=amount,
            status="pending",
            sbp_comment=None,
            yookassa_payment_id=None,
            created_at=utc_now(),
        )
        session.add(purchase)
        await session.commit()
        await session.refresh(purchase)

        try:
            payment = await yookassa_create_payment(
                amount=amount,
                description=f"AutoMute подписка ({plan})",
                metadata={
                    "kind": "automute",
                    "purchase_id": purchase.id,
                    "user_id": current_user.id,
                },
                return_url=f"{frontend_url}/automute",
            )
        except Exception as exc:
            purchase.status = "cancelled"
            await session.commit()
            raise HTTPException(status_code=502, detail=f"Не удалось создать платёж: {exc}")

        purchase.yookassa_payment_id = payment["id"]
        await session.commit()
        await session.refresh(purchase)

        return {
            "purchase": _purchase_to_dict(purchase),
            "confirmation_url": payment["confirmation_url"],
        }

    @automute_router.get(
        "/me/subscription",
        response_model=SubscriptionStatusResponse,
        summary="Текущий статус подписки и ключ",
    )
    async def _my_subscription(
        current_user: User = Depends(get_current_user_model),
        session: AsyncSession = Depends(get_session),
    ) -> dict[str, Any]:
        result = await session.execute(
            select(License)
            .where(License.user_id == current_user.id)
            .order_by(License.expires_at.desc(), License.created_at.desc())
        )
        licenses = result.scalars().all()

        active: License | None = None
        latest: License | None = None
        now = utc_now()
        for lic in licenses:
            if latest is None:
                latest = lic
            if lic.expires_at and lic.expires_at > now:
                active = lic
                break

        chosen = active or latest

        pending_result = await session.execute(
            select(AutoMutePurchase)
            .where(
                AutoMutePurchase.user_id == current_user.id,
                AutoMutePurchase.status == "pending",
            )
            .order_by(AutoMutePurchase.created_at.desc())
        )
        pending = pending_result.scalar_one_or_none()

        seconds_left: int | None = None
        if chosen and chosen.expires_at:
            delta = (chosen.expires_at - now).total_seconds()
            seconds_left = max(0, int(delta))

        return {
            "active": active is not None,
            "plan": chosen.plan if chosen else None,
            "license_key": chosen.key if chosen else None,
            "activated_at": dt_to_iso(chosen.activated_at) if chosen else None,
            "expires_at": dt_to_iso(chosen.expires_at) if chosen else None,
            "seconds_left": seconds_left,
            "pending_purchase": _purchase_to_dict(pending) if pending else None,
        }

    @automute_router.get(
        "/me/logs",
        response_model=AutoMuteLogsListResponse,
        summary="Логи нарушений текущего пользователя",
    )
    async def _my_logs(
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0),
        current_user: User = Depends(get_current_user_model),
        session: AsyncSession = Depends(get_session),
    ) -> dict[str, Any]:
        owner_filter = AutoMuteLog.user_id == current_user.id
        total = await session.scalar(select(func.count()).select_from(AutoMuteLog).where(owner_filter))
        result = await session.execute(
            select(AutoMuteLog)
            .where(owner_filter)
            .order_by(AutoMuteLog.triggered_at.desc(), AutoMuteLog.id.desc())
            .offset(offset)
            .limit(limit)
        )
        logs = result.scalars().all()
        items = [
            {
                "id": entry.id,
                "server_address": entry.server_address,
                "player_name": entry.player_name,
                "category_name": entry.category_name,
                "word": entry.word,
                "command": entry.command,
                "triggered_message": entry.triggered_message,
                "screenshot_url": _screenshot_url(entry.id) if entry.screenshot_url else None,
                "triggered_at": dt_to_iso(entry.triggered_at),
            }
            for entry in logs
        ]
        return {"items": items, "total": total}

    @automute_router.post(
        "/log",
        response_model=ModLogSubmitResponse,
        summary="Приём лога нарушения от мода",
    )
    @limiter.limit("60/minute")
    async def _submit_log(
        request: Request,
        body: ModLogSubmitRequest,
        session: AsyncSession = Depends(get_session),
    ) -> dict[str, Any]:
        payload = body.model_dump(exclude={"sign"}, exclude_unset=True)
        if not _verify_mod_signature(payload, body.sign):
            return signed_response({"success": False, "log_id": None, "message": "Bad signature"})

        lic_result = await session.execute(
            select(License)
            .where(
                License.hwid == body.hwid,
                License.used.is_(True),
            )
            .order_by(License.expires_at.desc())
            .limit(1)
        )
        lic = lic_result.scalars().first()
        now = utc_now()
        if not lic or not lic.expires_at or lic.expires_at < now:
            return signed_response({"success": False, "log_id": None, "message": "Лицензия не активна"})

        log = AutoMuteLog(
            user_id=lic.user_id,
            license_id=lic.id,
            hwid=body.hwid,
            server_address=body.server_address,
            player_name=body.player_name[:64],
            category_name=body.category_name[:128],
            word=(body.word or "")[:255] if body.word else None,
            command=body.command,
            triggered_message=body.triggered_message,
            triggered_at=now,
        )
        session.add(log)
        await session.commit()
        await session.refresh(log)

        return signed_response({"success": True, "log_id": log.id, "message": "ok"})

    @automute_router.post(
        "/log/{log_id}/screenshot",
        summary="Загрузка скриншота-доказательства к существующему логу",
        openapi_extra=IMAGE_UPLOAD_OPENAPI,
    )
    @limiter.limit("60/minute")
    async def _upload_screenshot(
        request: Request,
        log_id: int,
        hwid: str = Query(..., min_length=8, max_length=256),
        signature: str | None = Header(None, alias="X-Automute-Signature"),
        session: AsyncSession = Depends(get_session),
    ) -> dict[str, Any]:
        legacy_signature = signature is None and os.getenv("AUTOMUTE_ALLOW_LEGACY_QUERY_SIGNATURE", "").lower() == "true"
        if legacy_signature:
            signature = request.query_params.get("sign")
        if signature is None or not signature.isascii() or not hmac.compare_digest(
            hmac_sha256_hex(f"{hwid}|{log_id}"), signature,
        ):
            raise HTTPException(status_code=403, detail="Bad signature")
        if legacy_signature:
            logger.warning("AutoMute accepted deprecated screenshot query signature")

        log = await session.get(AutoMuteLog, log_id)
        if not log:
            raise HTTPException(status_code=404, detail="Лог не найден")
        if log.hwid != hwid:
            raise HTTPException(status_code=403, detail="HWID не совпадает")

        async with image_upload(request, MAX_SCREENSHOT_BYTES) as file:
            await asyncio.to_thread(_save_screenshot, file, log_id)

        url = _screenshot_url(log_id)
        if log.screenshot_url != url:
            log.screenshot_url = url
            await session.commit()
        return {"success": True, "url": url}

    @automute_router.get("/log/{log_id}/screenshot", summary="Скачать приватный скриншот")
    async def _download_screenshot(
        log_id: int,
        current_user: User = Depends(get_current_user_model),
        session: AsyncSession = Depends(get_session),
    ) -> Response:
        log = await session.get(AutoMuteLog, log_id)
        if not log or not log.screenshot_url or (log.user_id != current_user.id and current_user.role != "admin"):
            raise HTTPException(status_code=404, detail="Скриншот не найден")

        if log.screenshot_url == _screenshot_url(log.id):
            path = _safe_screenshot_path(SCREENSHOTS_DIR, Path(f"{log.id}.png"))
            return FileResponse(path, media_type="image/png", headers=SCREENSHOT_HEADERS)
        if log.screenshot_url.startswith(LEGACY_SCREENSHOT_PREFIX):
            relative = log.screenshot_url.removeprefix(LEGACY_SCREENSHOT_PREFIX)
            png = await asyncio.to_thread(_read_legacy_screenshot, log.id, relative)
            return Response(png, media_type="image/png", headers=SCREENSHOT_HEADERS)
        raise HTTPException(status_code=404, detail="Скриншот не найден")

    @automute_router.get(
        "/admin/purchases",
        response_model=list[AdminAutoMutePurchaseResponse],
        dependencies=[Depends(get_current_admin)],
        summary="Список покупок AutoMute (для админа)",
    )
    async def _admin_purchases(
        status_filter: str | None = Query(None, alias="status"),
        session: AsyncSession = Depends(get_session),
    ) -> list[dict[str, Any]]:
        query = (
            select(AutoMutePurchase, User, License)
            .select_from(AutoMutePurchase)
            .outerjoin(User, AutoMutePurchase.user_id == User.id)
            .outerjoin(License, AutoMutePurchase.license_id == License.id)
            .order_by(AutoMutePurchase.created_at.desc())
        )
        if status_filter:
            query = query.where(AutoMutePurchase.status == status_filter)

        result = await session.execute(query)
        rows = result.all()

        out: list[dict[str, Any]] = []
        for purchase, user, lic in rows:
            payload = _purchase_to_dict(purchase)
            payload["username"] = user.username if user else "Удалённый"
            payload["email"] = user.email if user else None
            payload["license_key"] = lic.key if lic else None
            out.append(payload)
        return out

    @automute_router.post(
        "/admin/purchases/{purchase_id}/confirm",
        response_model=AdminAutoMutePurchaseResponse,
        dependencies=[Depends(get_current_admin)],
        summary="Подтвердить покупку и выдать ключ",
    )
    async def _admin_confirm_purchase(
        purchase_id: str,
        session: AsyncSession = Depends(get_session),
    ) -> dict[str, Any]:
        purchase = await session.get(AutoMutePurchase, purchase_id)
        if not purchase:
            raise HTTPException(status_code=404, detail="Покупка не найдена")
        if purchase.status == "completed":
            raise HTTPException(status_code=400, detail="Покупка уже подтверждена")
        if purchase.status == "cancelled":
            raise HTTPException(status_code=400, detail="Покупка отменена")

        days = PLAN_DAYS[purchase.plan]
        now = utc_now()
        expires = now + timedelta(days=days)

        for _ in range(10):
            key = generate_license_key()
            existing = await session.execute(select(License).where(License.key == key))
            if not existing.scalar_one_or_none():
                break
        else:
            raise HTTPException(status_code=500, detail="Не удалось сгенерировать ключ")

        lic = License(
            key=key,
            used=False,
            expires_at=expires,
            created_at=now,
            user_id=purchase.user_id,
            plan=purchase.plan,
        )
        session.add(lic)
        await session.flush()

        purchase.status = "completed"
        purchase.completed_at = now
        purchase.license_id = lic.id
        await session.commit()
        await session.refresh(purchase)

        user = await session.get(User, purchase.user_id)
        payload = _purchase_to_dict(purchase)
        payload["username"] = user.username if user else "Удалённый"
        payload["email"] = user.email if user else None
        payload["license_key"] = key
        return payload

    @automute_router.post(
        "/admin/purchases/{purchase_id}/cancel",
        response_model=AdminAutoMutePurchaseResponse,
        dependencies=[Depends(get_current_admin)],
        summary="Отменить покупку",
    )
    async def _admin_cancel_purchase(
        purchase_id: str,
        session: AsyncSession = Depends(get_session),
    ) -> dict[str, Any]:
        purchase = await session.get(AutoMutePurchase, purchase_id)
        if not purchase:
            raise HTTPException(status_code=404, detail="Покупка не найдена")
        if purchase.status == "completed":
            raise HTTPException(status_code=400, detail="Покупка уже подтверждена")

        purchase.status = "cancelled"
        purchase.completed_at = utc_now()
        await session.commit()
        await session.refresh(purchase)

        user = await session.get(User, purchase.user_id)
        payload = _purchase_to_dict(purchase)
        payload["username"] = user.username if user else "Удалённый"
        payload["email"] = user.email if user else None
        payload["license_key"] = None
        return payload

    app.include_router(automute_router)
