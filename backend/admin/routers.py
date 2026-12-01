import secrets
from typing import Any

from auth.routers import generate_random_password, invalidate_reset_links
from billing.schemas import (
    AdminDonationResponse,
    AdminPurchaseResponse,
    PurchaseResponse,
)
from billing.service import (
    VALID_PURCHASE_STATUSES,
    _admin_purchase_to_response,
    _purchase_to_response,
)
from core.database import ensure_db_connection
from core.security import get_current_admin, get_password_hash, user_to_public_dict
from core.serialization import utc_iso_string as _to_iso
from core.time import utc_now
from database import (
    AdminResetRequest,
    Course,
    CoursePart,
    Donation,
    Purchase,
    User,
    get_session,
)
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter()


@router.get(path="/api/admin/users", dependencies=[Depends(get_current_admin)],)
async def get_users(
        session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    await ensure_db_connection(session)

    result = await session.execute(select(User))
    return [user_to_public_dict(user) for user in result.scalars().all()]


@router.get(path="/api/admin/reset-requests", dependencies=[Depends(get_current_admin)],)
async def get_reset_requests(
        session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    await ensure_db_connection(session)

    result = await session.execute(
        select(AdminResetRequest).where(AdminResetRequest.status == "pending")
    )
    requests = []
    for reset in result.scalars().all():
        requests.append({
            "id": reset.id,
            "user_id": reset.user_id,
            "username": reset.username,
            "status": reset.status,
            "requested_at": _to_iso(reset.requested_at),
            "completed_at": _to_iso(reset.completed_at)
        })
    return requests


@router.post(path="/api/admin/reset-password/{user_id}", dependencies=[Depends(get_current_admin)],)
async def admin_reset_password(
        user_id: str,
        session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    await ensure_db_connection(session)

    user_obj = await session.get(User, user_id)
    if not user_obj:
        raise HTTPException(status_code=404, detail="User not found")

    new_password = generate_random_password()
    user_obj.password_hash = get_password_hash(new_password)
    user_obj.auth_version = secrets.token_hex(16)
    await session.flush()
    await invalidate_reset_links(session, user_id)

    await session.execute(
        update(AdminResetRequest)
        .where(AdminResetRequest.user_id == user_id, AdminResetRequest.status == "pending")
        .values(status="completed", completed_at=utc_now())
    )

    await session.commit()

    return {"message": f"Password reset to {new_password}"}


@router.put(path="/api/admin/users/{user_id}/role", dependencies=[Depends(get_current_admin)],)
async def update_user_role(
        user_id: str,
        role: str,
        session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    await ensure_db_connection(session)
    if role not in ["user", "admin"]:
        raise HTTPException(status_code=400, detail="Invalid role")

    user_obj = await session.get(User, user_id)
    if not user_obj:
        raise HTTPException(status_code=404, detail="User not found")

    user_obj.role = role
    await session.commit()

    return {"message": "Role updated"}


@router.get(path="/api/admin/purchases", response_model=list[AdminPurchaseResponse],
         dependencies=[Depends(get_current_admin)],)
async def get_admin_purchases(
    status: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    await ensure_db_connection(session)

    if status is not None and status not in VALID_PURCHASE_STATUSES:
        raise HTTPException(status_code=400, detail="Недопустимый статус")

    query = (
        select(Purchase, User, Course, CoursePart)
        .select_from(Purchase)
        .outerjoin(User, Purchase.user_id == User.id)
        .outerjoin(Course, Purchase.course_id == Course.id)
        .outerjoin(CoursePart, Purchase.part_id == CoursePart.id)
        .order_by(Purchase.created_at.desc())
    )
    if status is not None:
        query = query.where(Purchase.status == status)

    result = await session.execute(query)
    rows = result.all()

    payload: list[dict[str, Any]] = []
    for purchase, user, course, part in rows:
        payload.append(
            _admin_purchase_to_response(
                purchase=purchase,
                username=user.username if user else "Удалённый пользователь",
                course_title=course.title if course else None,
                part_title=part.title if part else None,
            )
        )

    return payload


@router.put(path="/api/admin/purchases/{purchase_id}/status", response_model=PurchaseResponse,
         dependencies=[Depends(get_current_admin)],)
async def update_purchase_status(
    purchase_id: str,
    status: str,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    if status not in VALID_PURCHASE_STATUSES:
        raise HTTPException(status_code=400, detail="Недопустимый статус")

    purchase = await session.get(Purchase, purchase_id)
    if not purchase:
        raise HTTPException(status_code=404, detail="Покупка не найдена")

    purchase.status = status
    await session.commit()
    await session.refresh(purchase)

    return _purchase_to_response(purchase)


@router.get(
    path="/api/admin/donations",
    response_model=list[AdminDonationResponse],
    dependencies=[Depends(get_current_admin)],
)
async def get_admin_donations(
    status: str | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    await ensure_db_connection(session)

    if status is not None and status not in VALID_PURCHASE_STATUSES:
        raise HTTPException(status_code=400, detail="Недопустимый статус")

    query = select(Donation).order_by(Donation.created_at.desc())
    if status is not None:
        query = query.where(Donation.status == status)

    result = await session.execute(query)
    donations = result.scalars().all()

    return [
        {
            "id": d.id,
            "amount": d.amount,
            "message": d.message,
            "status": d.status,
            "created_at": _to_iso(d.created_at),
            "completed_at": _to_iso(d.completed_at),
        }
        for d in donations
    ]
