import ipaddress
import logging
import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from automute.models import AutoMutePurchase
from billing.schemas import DonateRequest, PurchaseResponse, PurchaseWithPaymentResponse
from billing.service import _purchase_to_response
from core.config import FRONTEND_URL, YOOKASSA_WEBHOOK_NETWORKS
from core.database import ensure_db_connection
from core.limiter import client_ip, limiter
from core.security import get_current_user_model
from core.time import utc_now
from database import Course, CoursePart, Donation, Purchase, User, get_session
from fastapi import APIRouter, Depends, HTTPException, Request
from payments import YOOKASSA_CURRENCY
from payments import create_payment as yookassa_create_payment
from payments import fetch_payment as yookassa_fetch_payment
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter()
PAYMENT_PROVIDER_UNAVAILABLE = "Payment provider temporarily unavailable"


logger = logging.getLogger(__name__)


@router.post(path="/api/courses/{course_id}/purchase", response_model=PurchaseWithPaymentResponse)
async def purchase_course(
    course_id: str,
    current_user: User = Depends(get_current_user_model),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    result = await session.execute(
        select(Course).where(
            Course.id == course_id,
            Course.is_published.is_(True),
        )
    )
    course = result.scalar_one_or_none()
    if not course:
        raise HTTPException(status_code=404, detail="Курс не найден")

    existing = await session.execute(
        select(Purchase).where(
            Purchase.user_id == current_user.id,
            Purchase.course_id == course.id,
            Purchase.part_id.is_(None),
            Purchase.status.in_(["pending", "completed"]),
        )
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=400,
            detail="Уже существует активная или завершённая покупка",
        )

    amount = int(course.price)
    is_free = amount == 0
    purchase_id = str(uuid.uuid4())

    purchase = Purchase(
        id=purchase_id,
        user_id=current_user.id,
        course_id=course.id,
        part_id=None,
        amount=amount,
        status="completed" if is_free else "pending",
        sbp_comment=None,
        yookassa_payment_id=None,
        created_at=utc_now(),
    )
    session.add(purchase)
    await session.commit()
    await session.refresh(purchase)

    if is_free:
        return {"purchase": _purchase_to_response(purchase), "confirmation_url": None}

    try:
        payment = await yookassa_create_payment(
            amount=amount,
            description=f"Курс: {course.title}",
            metadata={
                "kind": "course",
                "purchase_id": purchase.id,
                "user_id": current_user.id,
            },
            return_url=f"{FRONTEND_URL}/courses/{course.id}",
        )
    except Exception:
        logger.exception("Failed to create a YooKassa payment for course purchase %s", purchase.id)
        purchase.status = "cancelled"
        await session.commit()
        raise HTTPException(status_code=502, detail=PAYMENT_PROVIDER_UNAVAILABLE) from None

    purchase.yookassa_payment_id = payment["id"]
    await session.commit()
    await session.refresh(purchase)

    return {
        "purchase": _purchase_to_response(purchase),
        "confirmation_url": payment["confirmation_url"],
    }


@router.post(path="/api/courses/{course_id}/parts/{part_id}/purchase", response_model=PurchaseWithPaymentResponse)
async def purchase_course_part(
    course_id: str,
    part_id: str,
    current_user: User = Depends(get_current_user_model),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    part_result = await session.execute(
        select(CoursePart).where(
            CoursePart.id == part_id,
            CoursePart.course_id == course_id,
        )
    )
    part = part_result.scalar_one_or_none()
    if not part:
        raise HTTPException(status_code=404, detail="Раздел не найден")

    course_purchase_result = await session.execute(
        select(Purchase).where(
            Purchase.user_id == current_user.id,
            Purchase.course_id == course_id,
            Purchase.part_id.is_(None),
            Purchase.status == "completed",
        )
    )
    if course_purchase_result.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="У вас уже есть доступ через покупку курса")

    part_purchase_result = await session.execute(
        select(Purchase).where(
            Purchase.user_id == current_user.id,
            Purchase.part_id == part_id,
            Purchase.status.in_(["pending", "completed"]),
        )
    )
    if part_purchase_result.scalar_one_or_none():
        raise HTTPException(
            status_code=400,
            detail="Уже существует активная или завершённая покупка",
        )

    amount = int(part.price)
    should_complete = amount == 0 or part.is_preview

    purchase = Purchase(
        id=str(uuid.uuid4()),
        user_id=current_user.id,
        course_id=None,
        part_id=part.id,
        amount=amount,
        status="completed" if should_complete else "pending",
        sbp_comment=None,
        yookassa_payment_id=None,
        created_at=utc_now(),
    )

    session.add(purchase)
    await session.commit()
    await session.refresh(purchase)

    if should_complete:
        return {"purchase": _purchase_to_response(purchase), "confirmation_url": None}

    try:
        payment = await yookassa_create_payment(
            amount=amount,
            description=f"Раздел курса: {part.title}",
            metadata={
                "kind": "course_part",
                "purchase_id": purchase.id,
                "user_id": current_user.id,
            },
            return_url=f"{FRONTEND_URL}/courses/{course_id}",
        )
    except Exception:
        logger.exception("Failed to create a YooKassa payment for course part purchase %s", purchase.id)
        purchase.status = "cancelled"
        await session.commit()
        raise HTTPException(status_code=502, detail=PAYMENT_PROVIDER_UNAVAILABLE) from None

    purchase.yookassa_payment_id = payment["id"]
    await session.commit()
    await session.refresh(purchase)

    return {
        "purchase": _purchase_to_response(purchase),
        "confirmation_url": payment["confirmation_url"],
    }


@router.get(path="/api/me/purchases", response_model=list[PurchaseResponse])
async def get_my_purchases(
    current_user: User = Depends(get_current_user_model),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    await ensure_db_connection(session)
    result = await session.execute(
        select(Purchase)
        .where(Purchase.user_id == current_user.id)
        .order_by(Purchase.created_at.desc())
    )
    purchases = result.scalars().all()
    return [_purchase_to_response(purchase) for purchase in purchases]


async def _complete_course_purchase(session: AsyncSession, purchase: Purchase) -> None:
    if purchase.status == "completed":
        return
    purchase.status = "completed"
    await session.commit()


async def _complete_automute_purchase(session: AsyncSession, purchase: AutoMutePurchase) -> None:
    from automute.utils import PLAN_DAYS
    from license.models import License
    from license.utils import generate_license_key

    if purchase.status == "completed":
        return
    if purchase.status == "cancelled":
        return

    days = PLAN_DAYS[purchase.plan]
    now = utc_now()
    expires = now + timedelta(days=days)

    key: str | None = None
    for _ in range(10):
        candidate = generate_license_key()
        existing = await session.execute(select(License).where(License.key == candidate))
        if not existing.scalar_one_or_none():
            key = candidate
            break
    if key is None:
        raise RuntimeError("Не удалось сгенерировать ключ лицензии")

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


def _is_yookassa_webhook_sender(request: Request) -> bool:
    try:
        address = ipaddress.ip_address(client_ip(request))
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return any(address in network for network in YOOKASSA_WEBHOOK_NETWORKS)


def _payment_record_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        return None


def _matches_yookassa_amount(amount: Any, expected_value: int) -> bool:
    if not isinstance(amount, dict) or amount.get("currency") != YOOKASSA_CURRENCY:
        return False
    raw_value = amount.get("value")
    if not isinstance(raw_value, str):
        return False
    try:
        value = Decimal(raw_value)
    except InvalidOperation:
        return False
    return value.is_finite() and value == Decimal(expected_value)


@router.post(path="/api/payments/webhook")
async def yookassa_webhook(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if not _is_yookassa_webhook_sender(request):
        raise HTTPException(status_code=403, detail="Webhook sender is not allowed")

    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Невалидный JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Невалидный JSON")

    event = body.get("event")
    obj = body.get("object")
    payment_id = obj.get("id") if isinstance(obj, dict) else None
    if not isinstance(payment_id, str) or not payment_id.strip() or len(payment_id) > 64:
        raise HTTPException(status_code=400, detail="Нет id платежа в уведомлении")

    try:
        payment = await yookassa_fetch_payment(payment_id)
    except Exception:
        logger.exception("Failed to verify a YooKassa payment from a webhook")
        raise HTTPException(status_code=502, detail=PAYMENT_PROVIDER_UNAVAILABLE) from None

    payment_status = payment.get("status")
    cancelled = payment_status == "canceled"
    if not cancelled and (payment_status != "succeeded" or payment.get("paid") is not True):
        return {"ok": True, "ignored": True, "status": payment_status, "event": event}

    metadata = payment.get("metadata") or {}
    kind = metadata.get("kind")
    model: type[Purchase | AutoMutePurchase | Donation]
    if kind in ("course", "course_part"):
        model = Purchase
    elif kind == "automute":
        model = AutoMutePurchase
    elif kind == "donation":
        model = Donation
    else:
        return {"ok": True, "unmatched": True}

    record_id = _payment_record_id(metadata.get("donation_id" if model is Donation else "purchase_id"))
    if record_id is None:
        return {"ok": True, "ignored": True, "reason": "invalid_record_id"}

    await ensure_db_connection(session)
    record = await session.get(model, record_id, with_for_update=True)
    if record is None or record.yookassa_payment_id != payment_id:
        return {"ok": True, "unmatched": True}

    if not _matches_yookassa_amount(payment.get("amount"), record.amount):
        logger.warning(
            "YooKassa webhook amount or currency mismatch for payment %r and %s %s (expected %s %s)",
            payment_id, kind, record_id, record.amount, YOOKASSA_CURRENCY,
        )
        return {"ok": True, "ignored": True, "reason": "payment_amount_mismatch"}

    result: dict[str, Any] = {"ok": True, "kind": kind}
    if model is not Donation:
        result["purchase_id"] = record_id

    if cancelled:
        if record.status == "pending":
            record.status = "cancelled"
            await session.commit()
        return {**result, "cancelled": True}

    if isinstance(record, Purchase):
        await _complete_course_purchase(session, record)
    elif isinstance(record, AutoMutePurchase):
        await _complete_automute_purchase(session, record)
    elif record.status != "completed":
        record.status = "completed"
        record.completed_at = utc_now()
        await session.commit()
    return result


@router.post(path="/api/donate")
@limiter.limit("10/minute")
async def create_donation(
    request: Request,
    body: DonateRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    donation = Donation(
        id=str(uuid.uuid4()),
        amount=body.amount,
        message=((body.message or "").strip()[:200] or None),
        status="pending",
        created_at=utc_now(),
    )
    session.add(donation)
    await session.commit()
    await session.refresh(donation)

    try:
        payment = await yookassa_create_payment(
            amount=body.amount,
            description="Поддержка remod3",
            metadata={
                "kind": "donation",
                "donation_id": donation.id,
            },
            return_url=f"{FRONTEND_URL}/donate?thanks=1",
        )
    except Exception:
        logger.exception("Failed to create a YooKassa payment for donation %s", donation.id)
        donation.status = "cancelled"
        await session.commit()
        raise HTTPException(status_code=502, detail=PAYMENT_PROVIDER_UNAVAILABLE) from None

    donation.yookassa_payment_id = payment["id"]
    await session.commit()

    return {"confirmation_url": payment["confirmation_url"]}
