import asyncio
import re
import secrets
import string
import uuid
from contextlib import suppress
from datetime import timedelta
from typing import Any

import resend
import storage
from auth.profiles import (
    DEFAULT_DM_PRIVACY,
    _normalize_display_name,
    _normalize_privacy_dm,
    _prepare_avatar_image,
    get_or_create_profile,
    profile_to_dict,
    public_profile_to_dict,
)
from auth.schemas import (
    GoogleAuthPayload,
    GoogleLinkPayload,
    PasswordReset,
    PasswordResetRequest,
    ProfileUpdatePayload,
    UserCreate,
    UserLogin,
    WebSessionResponse,
)
from core.config import (
    ACCESS_TOKEN_EXPIRE_MINUTES,
    AVATARS_DIR,
    EMAIL_FROM,
    FRONTEND_URL,
    GOOGLE_CLIENT_ID,
    MAX_AVATAR_FILE_SIZE_BYTES,
    RESEND_API_KEY,
)
from core.database import ensure_db_connection
from core.limiter import limiter
from core.security import (
    COOKIE_OPTIONS,
    SESSION_COOKIE,
    create_access_token,
    get_current_user,
    get_current_user_model,
    get_password_hash,
    request_token,
    revoke_session,
    token_digest,
    user_to_public_dict,
    verify_password,
    web_session_claims,
)
from core.time import utc_now
from database import PasswordReset as PasswordResetModel
from database import User, UserProfile, get_session
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from google.auth.transport import requests as google_auth_requests
from google.oauth2 import id_token as google_id_token
from image_uploads import IMAGE_UPLOAD_OPENAPI, image_upload
from jwt import InvalidTokenError
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from vault.config import login_rate_limit

router = APIRouter()
if RESEND_API_KEY:
    resend.api_key = RESEND_API_KEY


def generate_reset_token() -> str:
    return secrets.token_urlsafe(32)


def generate_random_password(length: int = 20) -> str:
    chars = string.ascii_letters + string.digits
    chars += "!@#$%^&*"
    return "".join(secrets.choice(chars) for _ in range(length))


def mask_email(email: str) -> str:
    if not email or "@" not in email:
        return "***@***.***"

    local, domain = email.split("@", 1)

    if len(local) <= 2:
        masked_local = local[0] + "*" * (len(local) - 1) if len(local) > 1 else "*"
    else:
        masked_local = local[0] + "*" * (len(local) - 2) + local[-1]

    return f"{masked_local}@{domain}"


def _send_email_via_resend(to_email: str, subject: str, html_content: str, text_content: str | None = None) -> bool:
    if not RESEND_API_KEY:
        print("Error: RESEND_API_KEY is not configured.")
        return False

    try:
        params = {
            "from": f"remod3.ru <{EMAIL_FROM}>",
            "to": [to_email],
            "subject": subject,
            "html": html_content
        }
        if text_content:
            params["text"] = text_content

        r = resend.Emails.send(params)
        print(f"✅ Email sent to {to_email}. ID: {r.get('id')}")
        return True
    except Exception as e:
        print(f"❌ Failed to send email via Resend: {e}")
        return False


async def send_reset_link_email(email: str, token: str) -> bool:
    reset_link = f"{FRONTEND_URL}/password-reset?token={token}"

    subject = "Сброс пароля - remod3.ru"

    text_content = f"""
Вы запросили сброс пароля на remod3.ru.

Перейдите по ссылке для сброса пароля:
{reset_link}

Ссылка действительна 1 час.

Если вы не запрашивали сброс пароля, просто проигнорируйте это письмо.
"""

    html_content = f"""
<!DOCTYPE html>
<html>
<head>
    <meta charset="utf-8">
</head>
<body style="font-family: 'Segoe UI', Arial, sans-serif; background-color: #1e1f22; margin: 0; padding: 20px;">
    <div style="max-width: 500px; margin: 0 auto; background: #2b2d31; border-radius: 12px; overflow: hidden; border: 1px solid #404249;">
        <div style="background: linear-gradient(135deg, #5865F2 0%, #7289DA 100%); padding: 30px; text-align: center;">
            <h1 style="color: white; margin: 0; font-size: 24px;">Сброс пароля</h1>
        </div>
        <div style="padding: 30px;">
            <p style="color: #b5bac1; font-size: 16px; line-height: 1.6; margin: 0 0 20px 0;">
                Вы запросили сброс пароля для вашего аккаунта на remod3.ru.
            </p>
            <p style="color: #b5bac1; font-size: 16px; line-height: 1.6; margin: 0 0 25px 0;">
                Нажмите на кнопку ниже, чтобы создать новый пароль:
            </p>
            <div style="text-align: center; margin: 30px 0;">
                <a href="{reset_link}" style="display: inline-block; background: #5865f2; color: white; text-decoration: none; padding: 14px 40px; border-radius: 8px; font-weight: 600; font-size: 16px;">
                    Сбросить пароль
                </a>
            </div>
            <p style="color: #72767d; font-size: 14px; line-height: 1.6; margin: 25px 0 0 0;">
                Ссылка действительна <strong style="color: #b5bac1;">1 час</strong>.
            </p>
            <p style="color: #72767d; font-size: 14px; line-height: 1.6; margin: 15px 0 0 0;">
                Если вы не запрашивали сброс пароля, просто проигнорируйте это письмо.
            </p>
            <hr style="border: none; border-top: 1px solid #404249; margin: 25px 0;">
            <p style="color: #5a5d63; font-size: 12px; margin: 0;">
                Если кнопка не работает, скопируйте эту ссылку в браузер:<br>
                <a href="{reset_link}" style="color: #5865f2; word-break: break-all;">{reset_link}</a>
            </p>
        </div>
    </div>
</body>
</html>
"""

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None,
        _send_email_via_resend,
        email,
        subject,
        html_content,
        text_content
    )


def _password_login_limits() -> str:
    count, window = login_rate_limit()
    return f"5/minute;20/hour;{max(0, count)}/{max(1, window)} seconds"


def _start_web_session(response: Response, user: User) -> dict[str, Any]:
    lifetime = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    token = create_access_token(data={"sub": user.id, "auth_version": user.auth_version}, expires_delta=lifetime)
    response.set_cookie(SESSION_COOKIE, token, max_age=int(lifetime.total_seconds()), **COOKIE_OPTIONS)
    return {"user": user_to_public_dict(user)}


@router.post(path="/api/auth/register", response_model=WebSessionResponse)
@limiter.limit("3/minute;10/hour")
async def register(
    request: Request, response: Response, user: UserCreate, session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if len(user.password.encode("utf-8")) > 72:
        raise HTTPException(status_code=400, detail="Password must be at most 72 bytes")
    await ensure_db_connection(session)

    result = await session.execute(select(User).where(User.username == user.username))
    existing_user = result.scalar_one_or_none()
    if existing_user:
        raise HTTPException(status_code=400, detail="Username already registered")

    if user.email:
        result = await session.execute(select(User).where(User.email == user.email))
        existing_email = result.scalar_one_or_none()
        if existing_email:
            raise HTTPException(status_code=400, detail="Email already registered")

    user_id = str(uuid.uuid4())
    user_obj = User(
        id=user_id,
        username=user.username,
        email=user.email,
        password_hash=get_password_hash(user.password),
        role="user",
        created_at=utc_now(),
    )
    session.add(user_obj)
    session.add(
        UserProfile(
            user_id=user_id,
            display_name=user.username,
            bio="",
            avatar_url=None,
            accent_color=None,
            privacy_dm=DEFAULT_DM_PRIVACY,
            created_at=utc_now(),
            updated_at=utc_now(),
        )
    )
    await session.commit()

    return _start_web_session(response, user_obj)


@router.post(path="/api/auth/login", response_model=WebSessionResponse)
@limiter.limit(_password_login_limits)
async def login(
    request: Request, response: Response, user: UserLogin, session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if len(user.password.encode("utf-8")) > 72:
        raise HTTPException(status_code=401, detail="Incorrect username or password")
    await ensure_db_connection(session)
    result = await session.execute(select(User).where(User.username == user.username))
    db_user = result.scalar_one_or_none()
    if not db_user or not db_user.password_hash or not verify_password(user.password, db_user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return _start_web_session(response, db_user)


async def _unique_username_from_email(session: AsyncSession, email: str) -> str:
    base = re.sub(r"[^a-zA-Z0-9_]", "", email.split("@")[0]).lower() or "user"
    suffix = 0
    while True:
        suffix_text = str(suffix) if suffix else ""
        candidate = base[:50 - len(suffix_text)] + suffix_text
        result = await session.execute(select(User).where(User.username == candidate))
        if not result.scalar_one_or_none():
            return candidate
        suffix += 1


async def _verified_google_identity(credential: str) -> dict[str, Any]:
    if not GOOGLE_CLIENT_ID:
        raise HTTPException(status_code=500, detail="Google login is not configured")

    try:
        idinfo = await asyncio.to_thread(
            google_id_token.verify_oauth2_token,
            credential,
            google_auth_requests.Request(),
            GOOGLE_CLIENT_ID,
        )
    except ValueError:
        raise HTTPException(status_code=401, detail="Invalid Google token")

    if idinfo.get("email_verified") is not True:
        raise HTTPException(status_code=403, detail="Google email is not verified")
    return idinfo


@router.post(path="/api/auth/google", response_model=WebSessionResponse)
@limiter.limit("10/minute;30/hour")
async def google_login(
    request: Request, payload: GoogleAuthPayload, response: Response, session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    idinfo = await _verified_google_identity(payload.credential)
    await ensure_db_connection(session)

    google_id = idinfo["sub"]
    email = idinfo.get("email")

    result = await session.execute(select(User).where(User.google_id == google_id))
    db_user = result.scalar_one_or_none()

    if db_user is None:
        if not email:
            raise HTTPException(status_code=400, detail="Google account has no email")
        existing_email = await session.scalar(
            select(User.id).where(func.lower(User.email) == email.lower()).limit(1)
        )
        if existing_email is not None:
            raise HTTPException(
                status_code=409,
                detail="Войдите по паролю и подключите Google в настройках. Если забыли пароль, используйте его сброс.",
            )
        user_id = str(uuid.uuid4())
        username = await _unique_username_from_email(session, email)
        db_user = User(
            id=user_id,
            username=username,
            email=email,
            password_hash=None,
            google_id=google_id,
            role="user",
            created_at=utc_now(),
        )
        session.add(db_user)
        session.add(
            UserProfile(
                user_id=user_id,
                display_name=idinfo.get("name") or username,
                bio="",
                avatar_url=idinfo.get("picture"),
                accent_color=None,
                privacy_dm=DEFAULT_DM_PRIVACY,
                created_at=utc_now(),
                updated_at=utc_now(),
            )
        )

        try:
            await session.commit()
        except IntegrityError as exc:
            await session.rollback()
            raise HTTPException(status_code=409, detail="Не удалось создать аккаунт. Повторите вход.") from exc

    return _start_web_session(response, db_user)


@router.post(path="/api/auth/google/link", status_code=204)
@limiter.limit(_password_login_limits)
async def link_google(
    request: Request,
    payload: GoogleLinkPayload,
    user: User = Depends(get_current_user_model),
    session: AsyncSession = Depends(get_session),
) -> None:
    password_hash = user.password_hash
    if len(payload.password.encode("utf-8")) > 72 or not password_hash or not await asyncio.to_thread(
        verify_password, payload.password, password_hash,
    ):
        raise HTTPException(status_code=403, detail="Неверный пароль текущего аккаунта")
    idinfo = await _verified_google_identity(payload.credential)
    if not user.email or user.email.lower() != (idinfo.get("email") or "").lower():
        raise HTTPException(status_code=409, detail="Адрес Google должен совпадать с адресом аккаунта")
    google_id = idinfo["sub"]
    try:
        result = await session.execute(
            update(User).where(
                User.id == user.id,
                User.email == user.email,
                User.password_hash == password_hash,
                (User.google_id.is_(None) | (User.google_id == google_id)),
            ).values(google_id=google_id)
        )
        if result.rowcount != 1:
            raise HTTPException(status_code=409, detail="Аккаунт уже связан с другим Google или изменился")
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="Этот аккаунт Google уже связан с другим профилем") from exc


@router.post(path="/api/auth/logout", status_code=204)
async def logout(request: Request, session: AsyncSession = Depends(get_session)) -> Response:
    token = request_token(request)
    with suppress(InvalidTokenError):
        claims = web_session_claims(token)
        await revoke_session(session, token, int(claims["exp"]))
    response = Response(status_code=204)
    if SESSION_COOKIE in request.cookies:
        response.delete_cookie(SESSION_COOKIE, **COOKIE_OPTIONS)
    return response


@router.get(path="/api/auth/me")
async def get_me(current_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return current_user


@router.get(path="/api/me")
async def get_me_short(current_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return current_user


@router.get(path="/api/me/profile")
async def get_my_profile(
    current_user: User = Depends(get_current_user_model),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)
    profile = await get_or_create_profile(session, current_user)
    return {
        **profile_to_dict(current_user, profile),
        "can_link_google": bool(GOOGLE_CLIENT_ID and current_user.email and current_user.password_hash
                                and not current_user.google_id),
    }


@router.put(path="/api/me/profile")
async def update_my_profile(
    payload: ProfileUpdatePayload,
    current_user: User = Depends(get_current_user_model),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)
    profile = await get_or_create_profile(session, current_user, commit_on_create=False)

    if payload.display_name is not None:
        profile.display_name = _normalize_display_name(payload.display_name, current_user.username)

    if payload.bio is not None:
        profile.bio = payload.bio.strip()[:400]

    if payload.avatar_url is not None:
        profile.avatar_url = payload.avatar_url.strip()[:512] or None

    if payload.accent_color is not None:
        profile.accent_color = payload.accent_color.strip()[:32] or None

    if payload.privacy_dm is not None:
        profile.privacy_dm = _normalize_privacy_dm(payload.privacy_dm)

    profile.updated_at = utc_now()
    await session.commit()
    await session.refresh(profile)

    return profile_to_dict(current_user, profile)


@router.post(path="/api/me/avatar", openapi_extra=IMAGE_UPLOAD_OPENAPI)
async def upload_my_avatar(
    request: Request,
    current_user: User = Depends(get_current_user_model),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    async with image_upload(request, MAX_AVATAR_FILE_SIZE_BYTES) as file:
        jpeg_bytes = await asyncio.to_thread(_prepare_avatar_image, file)

    await ensure_db_connection(session)
    profile = await get_or_create_profile(session, current_user, commit_on_create=False)

    version = int(utc_now().timestamp())

    if storage.is_configured():
        public_url = await asyncio.to_thread(storage.upload_avatar, current_user.id, jpeg_bytes)
        profile.avatar_url = f"{public_url}?v={version}"
    else:
        avatar_path = AVATARS_DIR / f"{current_user.id}.jpg"
        avatar_path.write_bytes(jpeg_bytes)
        profile.avatar_url = f"/uploads/avatars/{current_user.id}.jpg?v={version}"

    profile.updated_at = utc_now()
    await session.commit()
    await session.refresh(profile)

    return profile_to_dict(current_user, profile)


@router.delete(path="/api/me/avatar")
async def delete_my_avatar(
    current_user: User = Depends(get_current_user_model),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)
    profile = await get_or_create_profile(session, current_user, commit_on_create=False)

    if storage.is_configured():
        with suppress(Exception):
            await asyncio.to_thread(storage.delete_avatar, current_user.id)
    else:
        avatar_path = AVATARS_DIR / f"{current_user.id}.jpg"
        with suppress(FileNotFoundError):
            avatar_path.unlink()

    profile.avatar_url = None
    profile.updated_at = utc_now()
    await session.commit()
    await session.refresh(profile)

    return profile_to_dict(current_user, profile)


@router.get(path="/api/users/{user_id}/profile")
async def get_user_public_profile(
    user_id: str,
    current_user: User = Depends(get_current_user_model),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)
    _ = current_user

    target_user_id = user_id.strip()
    if not target_user_id:
        raise HTTPException(status_code=400, detail="user_id is required")

    target_user = await session.get(User, target_user_id)
    if not target_user:
        raise HTTPException(status_code=404, detail="User not found")

    profile_result = await session.execute(select(UserProfile).where(UserProfile.user_id == target_user.id))
    profile = profile_result.scalar_one_or_none()
    return public_profile_to_dict(target_user, profile)


@router.get(path="/api/users/search")
async def search_users(
    q: str = "",
    limit: int = 20,
    current_user: User = Depends(get_current_user_model),
    session: AsyncSession = Depends(get_session),
) -> list[dict[str, Any]]:
    await ensure_db_connection(session)
    search_query = q.strip()
    if not search_query:
        return []

    safe_limit = min(max(limit, 1), 50)
    users_result = await session.execute(
        select(User)
        .where(
            User.id != current_user.id,
            User.username.ilike(f"%{search_query}%"),
        )
        .order_by(User.username.asc())
        .limit(safe_limit)
    )
    users = users_result.scalars().all()
    if not users:
        return []

    user_ids = [user.id for user in users]
    profiles_result = await session.execute(select(UserProfile).where(UserProfile.user_id.in_(user_ids)))
    profiles_map = {profile.user_id: profile for profile in profiles_result.scalars().all()}

    payload: list[dict[str, Any]] = []
    for user in users:
        profile = profiles_map.get(user.id)
        privacy_dm = _normalize_privacy_dm(profile.privacy_dm if profile else DEFAULT_DM_PRIVACY)
        payload.append({
            "id": user.id,
            "username": user.username,
            "display_name": _normalize_display_name(profile.display_name if profile else None, user.username),
            "avatar_url": profile.avatar_url if profile else None,
            "privacy_dm": privacy_dm,
            "can_receive_dm": privacy_dm != "none",
        })

    return payload


@router.post(path="/api/auth/password-reset-request")
@limiter.limit("3/15 minutes")
async def request_password_reset(
    request: Request,
    payload: PasswordResetRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await ensure_db_connection(session)

    email = payload.email.strip()
    result = await session.execute(
        select(User).where(func.lower(User.email) == email.lower()).order_by((User.email == email).desc()).limit(2)
    )
    matches = result.scalars().all()
    user = matches[0] if matches and (len(matches) == 1 or matches[0].email == email) else None

    if not user:
        return {
            "message": "Если этот email зарегистрирован, на него будет отправлена ссылка для сброса пароля"
        }

    reset_token = generate_reset_token()
    reset_id = str(uuid.uuid4())
    expires_at = utc_now() + timedelta(hours=1)

    reset = PasswordResetModel(
        id=reset_id,
        user_id=user.id,
        code="sha256:" + token_digest(reset_token),
        created_at=utc_now(),
        expires_at=expires_at,
        used=False,
    )
    session.add(reset)
    await session.commit()

    email_sent = await send_reset_link_email(user.email, reset_token)

    if not email_sent:
        print(f"Failed to send reset email to {user.email}")

    return {
        "message": "Если этот email зарегистрирован, на него будет отправлена ссылка для сброса пароля"
    }


@router.get(path="/api/auth/password-reset/verify")
@limiter.limit("15/minute;45/hour")
async def verify_reset_token(
    request: Request,
    token: str,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _active_reset(session, token)
    return {"valid": True}


async def _active_reset(session: AsyncSession, token: str) -> PasswordResetModel:
    await ensure_db_connection(session)
    reset_request = await session.scalar(
        select(PasswordResetModel).where(
            PasswordResetModel.code == "sha256:" + token_digest(token),
            PasswordResetModel.used.is_(False),
        )
    )
    if reset_request is None or reset_request.expires_at <= utc_now():
        raise HTTPException(status_code=400, detail="Недействительная или истёкшая ссылка")
    return reset_request


async def invalidate_reset_links(session: AsyncSession, user_id: str) -> None:
    await session.execute(update(PasswordResetModel).where(
        PasswordResetModel.user_id == user_id, PasswordResetModel.used.is_(False),
    ).values(used=True))


@router.post(path="/api/auth/password-reset")
@limiter.limit("5/minute;20/hour")
async def reset_password(
    request: Request, reset: PasswordReset, session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    if len(reset.new_password) < 6:
        raise HTTPException(status_code=400, detail="Пароль должен быть не менее 6 символов")
    if len(reset.new_password.encode("utf-8")) > 72:
        raise HTTPException(status_code=400, detail="Пароль должен занимать не более 72 байт")

    active = await _active_reset(session, reset.token)
    user = await session.get(User, active.user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Пользователь не найден")

    password_hash = await asyncio.to_thread(get_password_hash, reset.new_password)
    # Serialize password changes on the user row before touching reset rows.
    result = await session.execute(update(User).where(
        User.id == user.id, User.auth_version == user.auth_version,
    ).values(password_hash=password_hash, auth_version=secrets.token_hex(16)))
    if result.rowcount != 1:
        raise HTTPException(status_code=400, detail="Недействительная или истёкшая ссылка")
    consumed = await session.execute(update(PasswordResetModel).where(
        PasswordResetModel.id == active.id,
        PasswordResetModel.used.is_(False),
        PasswordResetModel.expires_at > utc_now(),
    ).values(used=True))
    if consumed.rowcount != 1:
        await session.rollback()
        raise HTTPException(status_code=400, detail="Недействительная или истёкшая ссылка")
    await invalidate_reset_links(session, user.id)
    await session.commit()

    return {"message": "Пароль успешно изменён"}
