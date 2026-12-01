import uuid
from typing import Any

from core.database import ensure_db_connection
from core.security import (
    _get_optional_user_from_request,
    get_current_admin,
    get_current_user_model,
)
from core.time import utc_now
from courses.schemas import (
    CourseCreate,
    CoursePartContentResponse,
    CoursePartCreate,
    CoursePartUpdate,
    CourseResponse,
    CourseUpdate,
)
from courses.service import (
    _course_part_to_response,
    _course_to_response,
    _has_access_to_part,
)
from database import Course, CoursePart, Purchase, User, get_session
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter()


@router.get(path="/api/courses", response_model=list[CourseResponse])
async def get_courses_catalog(session: AsyncSession = Depends(get_session),) -> list[dict[str, Any]]:
    await ensure_db_connection(session)
    result = await session.execute(
        select(Course)
        .where(Course.is_published.is_(True))
        .order_by(Course.created_at.desc())
    )
    courses = result.scalars().all()
    return [_course_to_response(course) for course in courses]


@router.get(path="/api/courses/all", response_model=list[CourseResponse], dependencies=[Depends(get_current_admin)],)
async def get_all_courses_admin(session: AsyncSession = Depends(get_session),) -> list[dict[str, Any]]:
    await ensure_db_connection(session)
    result = await session.execute(select(Course).order_by(Course.created_at.desc()))
    courses = result.scalars().all()
    return [_course_to_response(course) for course in courses]


@router.get(path="/api/courses/{course_id}", response_model=CourseResponse)
async def get_course_detail(
    course_id: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    course = await session.get(Course, course_id)
    optional_user = await _get_optional_user_from_request(request, session)
    is_admin_user = bool(optional_user and optional_user.role == "admin")

    if not course or (not course.is_published and not is_admin_user):
        raise HTTPException(status_code=404, detail="Курс не найден")

    parts_result = await session.execute(
        select(CoursePart)
        .where(CoursePart.course_id == course.id)
        .order_by(CoursePart.order.asc(), CoursePart.created_at.asc())
    )
    parts = parts_result.scalars().all()

    serialized_parts: list[dict[str, Any]] = []
    for part in parts:
        if optional_user:
            has_access = await _has_access_to_part(
                session,
                optional_user.id,
                part,
                is_admin_user=is_admin_user,
            )
        else:
            has_access = bool(part.is_preview)
        serialized_parts.append(_course_part_to_response(part, has_access=has_access))

    return _course_to_response(course, parts=serialized_parts)


@router.post(path="/api/courses", response_model=CourseResponse,
          status_code=201, dependencies=[Depends(get_current_admin)],)
async def create_course(
    payload: CourseCreate,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)
    now = utc_now()

    course = Course(
        id=str(uuid.uuid4()),
        title=payload.title,
        short_description=payload.short_description,
        description=payload.description,
        price=int(payload.price),
        cover_url=payload.cover_url,
        is_published=bool(payload.is_published),
        created_at=now,
        updated_at=now,
    )
    session.add(course)
    await session.commit()
    await session.refresh(course)

    return _course_to_response(course)


@router.put(path="/api/courses/{course_id}", response_model=CourseResponse, dependencies=[Depends(get_current_admin)],)
async def update_course(
    course_id: str,
    payload: CourseUpdate,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    course = await session.get(Course, course_id)
    if not course:
        raise HTTPException(status_code=404, detail="Курс не найден")

    update_data = payload.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(course, key, value)
    course.updated_at = utc_now()

    await session.commit()
    await session.refresh(course)
    return _course_to_response(course)


@router.delete(path="/api/courses/{course_id}", dependencies=[Depends(get_current_admin)],)
async def delete_course(
    course_id: str,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    await ensure_db_connection(session)

    course = await session.get(Course, course_id)
    if not course:
        raise HTTPException(status_code=404, detail="Курс не найден")

    parts_subquery = select(CoursePart.id).where(CoursePart.course_id == course_id)
    await session.execute(
        delete(Purchase).where(
            or_(
                Purchase.course_id == course_id,
                Purchase.part_id.in_(parts_subquery),
            )
        )
    )
    await session.execute(delete(CoursePart).where(CoursePart.course_id == course_id))
    await session.delete(course)
    await session.commit()

    return {"message": "Курс удалён"}


@router.post(path="/api/courses/{course_id}/parts", response_model=CoursePartContentResponse,
          status_code=201, dependencies=[Depends(get_current_admin)],)
async def create_course_part(
    course_id: str,
    payload: CoursePartCreate,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    course = await session.get(Course, course_id)
    if not course:
        raise HTTPException(status_code=404, detail="Курс не найден")

    now = utc_now()
    part = CoursePart(
        id=str(uuid.uuid4()),
        course_id=course_id,
        module_title=payload.module_title,
        title=payload.title,
        description=payload.description,
        content=payload.content,
        price=int(payload.price),
        order=int(payload.order),
        is_preview=bool(payload.is_preview),
        created_at=now,
        updated_at=now,
    )

    session.add(part)
    await session.commit()
    await session.refresh(part)

    return _course_part_to_response(part, has_access=True, include_content=True)


@router.put(path="/api/courses/{course_id}/parts/{part_id}", response_model=CoursePartContentResponse,
         dependencies=[Depends(get_current_admin)],)
async def update_course_part(
    course_id: str,
    part_id: str,
    payload: CoursePartUpdate,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    part = await session.get(CoursePart, part_id)
    if not part or part.course_id != course_id:
        raise HTTPException(status_code=404, detail="Раздел не найден")

    update_data = payload.model_dump(exclude_unset=True)
    for key, value in update_data.items():
        setattr(part, key, value)
    part.updated_at = utc_now()

    await session.commit()
    await session.refresh(part)

    return _course_part_to_response(part, has_access=True, include_content=True)


@router.delete(path="/api/courses/{course_id}/parts/{part_id}", dependencies=[Depends(get_current_admin)],)
async def delete_course_part(
    course_id: str,
    part_id: str,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    await ensure_db_connection(session)

    part = await session.get(CoursePart, part_id)
    if not part or part.course_id != course_id:
        raise HTTPException(status_code=404, detail="Раздел не найден")

    await session.execute(delete(Purchase).where(Purchase.part_id == part_id))
    await session.delete(part)
    await session.commit()

    return {"message": "Раздел удалён"}


@router.get(path="/api/courses/{course_id}/parts/{part_id}/content", response_model=CoursePartContentResponse)
async def get_course_part_content(
    course_id: str,
    part_id: str,
    current_user: User = Depends(get_current_user_model),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    part = await session.get(CoursePart, part_id)
    if not part or part.course_id != course_id:
        raise HTTPException(status_code=404, detail="Раздел не найден")

    has_access = await _has_access_to_part(
        session,
        current_user.id,
        part,
        is_admin_user=current_user.role == "admin",
    )
    if not has_access:
        raise HTTPException(status_code=403, detail="Требуется покупка")

    return _course_part_to_response(part, has_access=True, include_content=True)
