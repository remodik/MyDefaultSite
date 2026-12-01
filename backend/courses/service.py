from typing import Any

from core.serialization import utc_iso_string as _to_iso
from database import Course, CoursePart, Purchase
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


def _course_to_response(
    course: Course,
    parts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": course.id,
        "title": course.title,
        "short_description": course.short_description or "",
        "description": course.description or "",
        "price": int(course.price),
        "cover_url": course.cover_url,
        "is_published": bool(course.is_published),
        "created_at": _to_iso(course.created_at),
        "updated_at": _to_iso(course.updated_at),
    }
    if parts is not None:
        payload["parts"] = parts
    return payload


def _course_part_to_response(
    part: CoursePart,
    has_access: bool,
    include_content: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": part.id,
        "course_id": part.course_id,
        "module_title": part.module_title or "",
        "title": part.title,
        "description": part.description or "",
        "price": int(part.price),
        "order": int(part.order),
        "is_preview": bool(part.is_preview),
        "has_access": bool(has_access),
        "created_at": _to_iso(part.created_at),
        "updated_at": _to_iso(part.updated_at),
    }
    if include_content:
        payload["content"] = part.content or ""
    return payload


async def _has_access_to_part(
    session: AsyncSession,
    user_id: str,
    part: CoursePart,
    is_admin_user: bool = False,
) -> bool:
    if is_admin_user or part.is_preview:
        return True

    result = await session.execute(
        select(Purchase).where(
            Purchase.user_id == user_id,
            Purchase.course_id == part.course_id,
            Purchase.part_id.is_(None),
            Purchase.status == "completed",
        )
    )
    if result.scalar_one_or_none():
        return True

    result = await session.execute(
        select(Purchase).where(
            Purchase.user_id == user_id,
            Purchase.part_id == part.id,
            Purchase.status == "completed",
        )
    )
    return result.scalar_one_or_none() is not None
