"""Authentication for the licensing subsystem.

Two *separate* audiences, deliberately kept apart:

* :func:`get_current_admin` — you, the owner. Reuses the site's JWT (same
  ``SECRET_KEY`` / ``users`` table) and requires ``role == "admin"``.
* :func:`get_current_portal_client` — a paying client in the self-service
  portal, authenticated by presenting a **license key** (see
  :mod:`licensing.portal_routes`). No password, no account: the key *is* the
  credential, exactly as it is for the bot.

Both token families are signed with the same secret, so they are told apart by
a mandatory ``typ`` claim and each dependency rejects the other's tokens. A
portal token must never be usable as an admin token.

Defined here — rather than imported from ``server`` — to avoid a circular
import, since ``server`` imports the licensing routers.
"""

from __future__ import annotations

from datetime import timedelta

import jwt
from core.security import (
    ALGORITHM,
    PORTAL_SESSION_COOKIE,
    SECRET_KEY,
    request_token,
    session_subject,
)
from core.time import utc_now
from database import User, get_session
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import InvalidTokenError as JWTError
from licensing.models import LicClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

PORTAL_TOKEN_TYPE = "lic_portal"
PORTAL_TOKEN_TTL_HOURS = 24 * 7

portal_scheme = HTTPBearer(auto_error=False)


async def get_current_admin(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        user_id = session_subject(request_token(request))
    except JWTError as exc:
        raise credentials_exception from exc

    result = await session.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise credentials_exception
    if user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    return user


# --------------------------------------------------------------------------- #
# Client portal
# --------------------------------------------------------------------------- #
def create_portal_token(client_id: int, token_version: str) -> str:
    """Issue a portal session token for a client.

    Scoped to the *client*, not to the license they logged in with: one client
    may hold several licenses and expects to see them all in one place.
    """
    expires_at = utc_now() + timedelta(hours=PORTAL_TOKEN_TTL_HOURS)
    return jwt.encode(
        {"sub": str(client_id), "typ": PORTAL_TOKEN_TYPE, "exp": expires_at, "token_version": token_version},
        SECRET_KEY,
        algorithm=ALGORITHM,
    )


async def get_current_portal_client(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(portal_scheme),
    session: AsyncSession = Depends(get_session),
) -> LicClient:
    """Resolve an active client whose portal session is still valid."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    token = request.cookies.get(PORTAL_SESSION_COOKIE) or (credentials.credentials if credentials else None)
    if token is None:
        raise credentials_exception

    try:
        payload = jwt.decode(
            token, SECRET_KEY, algorithms=[ALGORITHM], options={"require": ["exp", "sub", "token_version"]}
        )
    except JWTError as exc:  # bad signature, or expired
        raise credentials_exception from exc

    if payload.get("typ") != PORTAL_TOKEN_TYPE:
        raise credentials_exception

    raw_id = payload.get("sub")
    try:
        client_id = int(raw_id)
    except (TypeError, ValueError) as exc:
        raise credentials_exception from exc

    client = await session.get(LicClient, client_id)
    if client is None:  # client deleted since the token was issued
        raise credentials_exception
    require_active_portal_client(client)
    if payload["token_version"] != client.token_version:
        raise credentials_exception
    return client


def require_active_portal_client(client: LicClient) -> None:
    if not client.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ к порталу заблокирован")
