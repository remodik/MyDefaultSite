from typing import Any

from core.config import SBP_BANK, SBP_PHONE, SBP_RECIPIENT
from core.serialization import utc_iso_string as _to_iso
from database import Purchase

VALID_PURCHASE_STATUSES = {"pending", "completed", "cancelled"}


def _purchase_to_response(purchase: Purchase) -> dict[str, Any]:
    return {
        "id": purchase.id,
        "user_id": purchase.user_id,
        "course_id": purchase.course_id,
        "part_id": purchase.part_id,
        "amount": int(purchase.amount),
        "status": purchase.status,
        "sbp_comment": purchase.sbp_comment,
        "yookassa_payment_id": purchase.yookassa_payment_id,
        "created_at": _to_iso(purchase.created_at),
    }


def _admin_purchase_to_response(
    purchase: Purchase,
    username: str,
    course_title: str | None,
    part_title: str | None,
) -> dict[str, Any]:
    payload = _purchase_to_response(purchase)
    payload["username"] = username
    payload["course_title"] = course_title
    payload["part_title"] = part_title
    return payload


def _build_sbp_details(amount: int, comment: str) -> dict[str, Any]:
    return {
        "phone": SBP_PHONE,
        "bank": SBP_BANK,
        "recipient": SBP_RECIPIENT,
        "amount": int(amount),
        "comment": comment,
        "instruction": f"Переведите {amount} ₽ на {SBP_PHONE} ({SBP_BANK}) с комментарием {comment}",
    }
