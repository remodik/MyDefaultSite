import re
import uuid
from typing import Any

import httpx
from content.schemas import ContactMessage, ServiceCreate, ServiceUpdate, WorkUpdate
from core.config import DISCORD_WEBHOOK_URL
from core.database import ensure_db_connection
from core.limiter import limiter
from core.security import _get_optional_user_from_request, get_current_admin
from core.serialization import utc_iso_string as _to_iso
from core.time import utc_now
from database import Service, Work, get_session
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter()


_WORKS_SLUG_RE = re.compile(r"[^a-z0-9\-]+")
_PRIVATE_WORK_HEADERS = {"Cache-Control": "private, no-store"}


def _slugify_work_title(title: str) -> str:
    base = title.strip().lower()
    translit_map = str.maketrans({
        "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
        "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
        "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
        "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sch",
        "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    })
    base = base.translate(translit_map)
    base = base.replace(" ", "-")
    base = _WORKS_SLUG_RE.sub("-", base)
    base = base.strip("-")
    return base[:150] or "work"


@router.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


def service_to_dict(service: Service) -> dict[str, Any]:
    return {
        "id": service.id,
        "name": service.name,
        "description": service.description,
        "price": service.price,
        "estimated_time": service.estimated_time,
        "payment_methods": service.payment_methods,
        "frameworks": service.frameworks,
        "created_at": _to_iso(service.created_at),
        "updated_at": _to_iso(service.updated_at),
    }


@router.get("/api/services")
async def get_services(session: AsyncSession = Depends(get_session),) -> list[dict[str, Any]]:
    await ensure_db_connection(session)
    result = await session.execute(select(Service))
    services = [service_to_dict(service) for service in result.scalars().all()]
    return services


@router.post(path="/api/services", dependencies=[Depends(get_current_admin)],)
async def create_service(
        service: ServiceCreate,
        session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)
    service_id = str(uuid.uuid4())
    service_obj = Service(
        id=service_id,
        name=service.name,
        description=service.description,
        price=service.price,
        estimated_time=service.estimated_time,
        payment_methods=service.payment_methods,
        frameworks=service.frameworks,
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    session.add(service_obj)
    await session.commit()
    return service_to_dict(service_obj)


@router.put(path="/api/services/{service_id}", dependencies=[Depends(get_current_admin)],)
async def update_service(
        service_id: str,
        service: ServiceUpdate,
        session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)
    service_obj = await session.get(Service, service_id)
    if not service_obj:
        raise HTTPException(status_code=404, detail="Service not found")

    update_data = {k: v for k, v in service.dict().items() if v is not None}
    if not update_data:
        raise HTTPException(status_code=400, detail="No fields to update")

    for key, value in update_data.items():
        setattr(service_obj, key, value)
    service_obj.updated_at = utc_now()

    await session.commit()
    await session.refresh(service_obj)
    return service_to_dict(service_obj)


@router.delete(path="/api/services/{service_id}", dependencies=[Depends(get_current_admin)],)
async def delete_service(
        service_id: str,
        session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    await ensure_db_connection(session)
    service_obj = await session.get(Service, service_id)
    if not service_obj:
        raise HTTPException(status_code=404, detail="Service not found")

    await session.delete(service_obj)
    await session.commit()
    return {"message": "Service deleted"}


@router.post(path="/api/contact")
@limiter.limit("3/hour")
async def send_contact_message(contact: ContactMessage, request: Request) -> dict[str, Any]:
    if not DISCORD_WEBHOOK_URL:
        raise HTTPException(status_code=503, detail="Discord webhook not configured")

    embed = {
        "title": f"📬 Новое сообщение: {contact.subject}",
        "color": 0x5865F2,
        "fields": [
            {"name": "👤 Имя", "value": contact.name, "inline": True},
            {"name": "📧 Email", "value": contact.email, "inline": True},
            {"name": "📝 Тема", "value": contact.subject, "inline": False},
            {"name": "💬 Сообщение", "value": contact.message[:1024], "inline": False},
        ],
        "timestamp": _to_iso(utc_now()),
        "footer": {"text": "remod3 contact form"}
    }

    if contact.phone:
        embed["fields"].insert(2, {"name": "📞 Телефон", "value": contact.phone, "inline": True})

    async with httpx.AsyncClient() as client:
        response = await client.post(
            DISCORD_WEBHOOK_URL,
            json={"embeds": [embed]},
            timeout=10.0
        )

    if response.status_code in (200, 204):
        return {"success": True, "message": "Сообщение отправлено"}
    else:
        raise HTTPException(status_code=500, detail="Failed to send message")


def _work_to_dict(work: Work, include_html: bool = False) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": work.id,
        "slug": work.slug,
        "title": work.title,
        "description": work.description or "",
        "subject": work.subject or "",
        "display_date": work.display_date or "",
        "icon": work.icon or "book",
        "tags": [t.strip() for t in (work.tags or "").split(",") if t.strip()],
        "is_published": bool(work.is_published),
        "sort_order": int(work.sort_order),
        "created_at": _to_iso(work.created_at),
        "updated_at": _to_iso(work.updated_at),
    }
    if include_html:
        payload["html_content"] = work.html_content or ""
    return payload


@router.get(path="/api/works")
async def list_works(request: Request, session: AsyncSession = Depends(get_session),) -> list[dict[str, Any]]:
    await ensure_db_connection(session)
    optional_user = await _get_optional_user_from_request(request, session)
    is_admin_user = bool(optional_user and optional_user.role == "admin")

    query = select(Work).order_by(Work.sort_order.desc(), Work.created_at.desc())
    if not is_admin_user:
        query = query.where(Work.is_published.is_(True))

    result = await session.execute(query)
    return [_work_to_dict(w) for w in result.scalars().all()]


@router.get(path="/api/works/{slug}")
async def get_work_meta(
    slug: str,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)
    optional_user = await _get_optional_user_from_request(request, session)
    is_admin_user = bool(optional_user and optional_user.role == "admin")

    result = await session.execute(select(Work).where(Work.slug == slug))
    work = result.scalar_one_or_none()
    if not work or (not work.is_published and not is_admin_user):
        raise HTTPException(status_code=404, detail="Работа не найдена", headers=_PRIVATE_WORK_HEADERS)

    if not work.is_published:
        response.headers.update(_PRIVATE_WORK_HEADERS)
    return _work_to_dict(work)


@router.get(path="/api/works/{slug}/raw")
async def get_work_raw_html(
    slug: str,
    request: Request,
    session: AsyncSession = Depends(get_session),
):
    from fastapi.responses import HTMLResponse

    await ensure_db_connection(session)
    optional_user = await _get_optional_user_from_request(request, session)
    is_admin_user = bool(optional_user and optional_user.role == "admin")

    result = await session.execute(select(Work).where(Work.slug == slug))
    work = result.scalar_one_or_none()
    if not work or (not work.is_published and not is_admin_user):
        raise HTTPException(status_code=404, detail="Работа не найдена", headers=_PRIVATE_WORK_HEADERS)

    return HTMLResponse(content=work.html_content or "", headers={
        "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline' https:; img-src https: data:; font-src https: data:; base-uri 'none'; form-action 'none'",
        "X-Content-Type-Options": "nosniff",
        **(_PRIVATE_WORK_HEADERS if not work.is_published else {}),
    })


@router.post(path="/api/works", dependencies=[Depends(get_current_admin)],)
async def create_work(
    file: UploadFile = File(...),
    title: str = Form(...),
    description: str = Form(""),
    subject: str = Form(""),
    display_date: str = Form(""),
    icon: str = Form("book"),
    tags: str = Form(""),
    slug: str = Form(""),
    is_published: bool = Form(True),
    sort_order: int = Form(0),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    if not file.filename or not file.filename.lower().endswith((".html", ".htm")):
        raise HTTPException(status_code=400, detail="Нужен файл .html / .htm")

    raw = await file.read()
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Файл слишком большой (макс. 5 МБ)")

    try:
        html_text = raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            html_text = raw.decode("cp1251")
        except UnicodeDecodeError as exc:
            raise HTTPException(status_code=400, detail="Не удалось определить кодировку (используй UTF-8)") from exc

    final_slug = (slug or "").strip().lower() or _slugify_work_title(title)
    base_slug = final_slug
    counter = 1
    while True:
        existing = await session.execute(select(Work).where(Work.slug == final_slug))
        if not existing.scalar_one_or_none():
            break
        counter += 1
        final_slug = f"{base_slug}-{counter}"

    work = Work(
        id=str(uuid.uuid4()),
        slug=final_slug,
        title=title.strip(),
        description=description.strip(),
        subject=subject.strip(),
        display_date=display_date.strip(),
        icon=icon.strip() or "book",
        tags=tags.strip(),
        html_content=html_text,
        is_published=bool(is_published),
        sort_order=int(sort_order),
        created_at=utc_now(),
        updated_at=utc_now(),
    )
    session.add(work)
    await session.commit()
    await session.refresh(work)

    return _work_to_dict(work)


@router.put(path="/api/works/{slug}", dependencies=[Depends(get_current_admin)])
async def update_work(
    slug: str,
    payload: WorkUpdate,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)
    result = await session.execute(select(Work).where(Work.slug == slug))
    work = result.scalar_one_or_none()
    if not work:
        raise HTTPException(status_code=404, detail="Работа не найдена")

    update_data = payload.model_dump(exclude_unset=True)

    new_slug = update_data.pop("slug", None)
    if new_slug:
        new_slug = new_slug.strip().lower()
        if new_slug != work.slug:
            existing = await session.execute(
                select(Work).where(Work.slug == new_slug, Work.id != work.id)
            )
            if existing.scalar_one_or_none():
                raise HTTPException(status_code=400, detail="Slug занят")
            work.slug = new_slug

    for key, value in update_data.items():
        if isinstance(value, str):
            value = value.strip() if key != "description" else value
        setattr(work, key, value)

    work.updated_at = utc_now()
    await session.commit()
    await session.refresh(work)
    return _work_to_dict(work)


@router.put(path="/api/works/{slug}/content", dependencies=[Depends(get_current_admin)],)
async def replace_work_content(
    slug: str,
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)
    result = await session.execute(select(Work).where(Work.slug == slug))
    work = result.scalar_one_or_none()
    if not work:
        raise HTTPException(status_code=404, detail="Работа не найдена")

    if not file.filename or not file.filename.lower().endswith((".html", ".htm")):
        raise HTTPException(status_code=400, detail="Нужен файл .html / .htm")

    raw = await file.read()
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Файл слишком большой (макс. 5 МБ)")
    try:
        html_text = raw.decode("utf-8")
    except UnicodeDecodeError:
        html_text = raw.decode("cp1251", errors="replace")

    work.html_content = html_text
    work.updated_at = utc_now()
    await session.commit()
    await session.refresh(work)
    return _work_to_dict(work)


@router.delete(path="/api/works/{slug}", dependencies=[Depends(get_current_admin)],)
async def delete_work(
    slug: str,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    await ensure_db_connection(session)
    result = await session.execute(select(Work).where(Work.slug == slug))
    work = result.scalar_one_or_none()
    if not work:
        raise HTTPException(status_code=404, detail="Работа не найдена")

    await session.delete(work)
    await session.commit()
    return {"message": "Работа удалена"}
