import os
import secrets
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any

import bcrypt
import jwt
from core.config import ALLOWED_ORIGINS
from core.serialization import utc_iso_string as _to_iso
from core.time import utc_now
from database import RevokedSession, User, get_session
from fastapi import Depends, HTTPException, Request, WebSocket, status
from fastapi.responses import JSONResponse
from fastapi.security.utils import get_authorization_scheme_param
from jwt import InvalidTokenError as JWTError
from sqlalchemy import delete, exists, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY or len(SECRET_KEY) < 32:
    raise RuntimeError("SECRET_KEY must be set and at least 32 characters long")

ALGORITHM = "HS256"
SESSION_COOKIE = "__Host-remod3_session"
PORTAL_SESSION_COOKIE = "__Host-remod3_portal"
COOKIE_OPTIONS = {"httponly": True, "secure": True, "samesite": "lax", "path": "/"}


def request_token(request: Request) -> str | None:
    return cookie_or_bearer(request, SESSION_COOKIE)


def cookie_or_bearer(request: Request, cookie: str) -> str | None:
    token = request.cookies.get(cookie)
    if token:
        return token
    scheme, token = get_authorization_scheme_param(request.headers.get("Authorization"))
    return token if scheme.lower() == "bearer" and token else None


def web_session_claims(token: str | None) -> dict[str, Any]:
    if not token:
        raise JWTError("Missing session")
    claims = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM], options={"require": ["exp"]})
    subject = claims.get("sub")
    if claims.get("typ") is not None or not isinstance(subject, str) or not 1 <= len(subject) <= 36:
        raise JWTError("Invalid web session")
    return claims


def token_digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def _session_digest(token: str) -> str:
    # Call only after verification. The signing input has a stable representation.
    return token_digest(token.rsplit(".", 1)[0])


def is_revoked(token: str):
    return exists().where(RevokedSession.digest == _session_digest(token))


def session_user_query(token: str, claims: dict[str, Any]):
    return select(User).where(
        User.id == claims["sub"], User.auth_version == claims.get("auth_version"), ~is_revoked(token),
    )


async def revoke_session(session: AsyncSession, token: str, expires_at: int) -> None:
    await session.execute(delete(RevokedSession).where(RevokedSession.expires_at <= utc_now()))
    try:
        async with session.begin_nested():
            session.add(RevokedSession(
                digest=_session_digest(token), expires_at=datetime.fromtimestamp(expires_at, UTC),
            ))
    except IntegrityError:
        # A concurrent or retried logout can have already stored this digest.
        if not await session.scalar(select(is_revoked(token))):
            raise
    await session.commit()


def _is_trusted_site_origin(connection: Request | WebSocket) -> bool:
    origin = connection.headers.get("Origin")
    if not origin or origin == "null":
        return False
    url = connection.url
    scheme = {"ws": "http", "wss": "https"}.get(url.scheme, url.scheme)
    return origin == f"{scheme}://{url.netloc}" or origin in ALLOWED_ORIGINS or origin in {
        "https://remod3.ru", "https://www.remod3.ru",
    }


_SESSION_ROUTES = {
    "/api/auth/login", "/api/auth/register", "/api/auth/google", "/api/auth/google/link", "/api/auth/logout",
    "/api/v1/licensing/portal/login", "/api/v1/licensing/portal/logout",
}


async def protect_web_session(request: Request, call_next):
    has_cookie = SESSION_COOKIE in request.cookies or PORTAL_SESSION_COOKIE in request.cookies
    session_route = request.url.path in _SESSION_ROUTES
    browser_request = "origin" in request.headers or "sec-fetch-site" in request.headers
    if request.method not in {"GET", "HEAD", "OPTIONS"} and (
        has_cookie or (session_route and browser_request)
    ) and not _is_trusted_site_origin(request):
        return JSONResponse({"detail": "Untrusted request origin"}, status_code=403)
    response = await call_next(request)
    if (
        has_cookie
        or session_route
        or request.url.path in {"/api/auth/me", "/api/me"}
        or request.url.path.startswith("/api/v1/licensing/portal/")
    ):
        response.headers["Cache-Control"] = "private, no-store"
    return response


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return bcrypt.checkpw(plain_password.encode('utf-8'), hashed_password.encode('utf-8'))


def get_password_hash(password: str) -> str:
    return bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')


def create_access_token(data: dict, expires_delta: timedelta | None = None) -> str:
    to_encode = data.copy()
    expire = datetime.now(UTC) + (expires_delta or timedelta(minutes=15))
    to_encode.update({"exp": expire, "jti": secrets.token_hex(16)})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


def user_to_public_dict(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "role": user.role,
        "created_at": _to_iso(user.created_at),
    }


async def get_current_user_model(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    token = request_token(request)
    try:
        claims = web_session_claims(token)
    except JWTError as exc:
        raise credentials_exception from exc

    try:
        result = await session.execute(session_user_query(token, claims))
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Database connection failed. Ensure DATABASE_URL is correct.") from exc
    user = result.scalar_one_or_none()
    if user is None:
        raise credentials_exception
    return user


async def get_current_user(current_user: User = Depends(get_current_user_model)) -> dict[str, Any]:
    return user_to_public_dict(current_user)


async def get_current_admin(current_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    return current_user


async def _get_optional_user_from_request(request: Request, session: AsyncSession) -> User | None:
    try:
        return await get_current_user_model(request, session)
    except HTTPException:
        return None
