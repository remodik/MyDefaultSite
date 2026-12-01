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

import secrets
from datetime import timedelta

import jwt
from core.security import (
    ALGORITHM,
    PORTAL_SESSION_COOKIE,
    SECRET_KEY,
    get_current_user_model,
    is_revoked,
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

async def get_current_admin(user: User = Depends(get_current_user_model)) -> User:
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
        {"sub": str(client_id), "typ": PORTAL_TOKEN_TYPE, "exp": expires_at,
         "token_version": token_version, "jti": secrets.token_hex(16)},
        SECRET_KEY,
        algorithm=ALGORITHM,
    )


def portal_session_claims(token: str | None) -> dict:
    if not token:
        raise JWTError("Missing portal session")
    claims = jwt.decode(
        token, SECRET_KEY, algorithms=[ALGORITHM], options={"require": ["exp", "sub", "token_version"]}
    )
    if claims.get("typ") != PORTAL_TOKEN_TYPE:
        raise JWTError("Invalid portal session")
    return claims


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
    try:
        payload = portal_session_claims(token)
    except JWTError as exc:  # bad signature, or expired
        raise credentials_exception from exc

    raw_id = payload.get("sub")
    try:
        client_id = int(raw_id)
    except (TypeError, ValueError) as exc:
        raise credentials_exception from exc

    result = await session.execute(select(LicClient, is_revoked(token)).where(LicClient.id == client_id))
    row = result.one_or_none()
    if row is None:
        raise credentials_exception
    client, revoked = row
    require_active_portal_client(client)
    if revoked or payload["token_version"] != client.token_version:
        raise credentials_exception
    return client


def require_active_portal_client(client: LicClient) -> None:
    if not client.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Доступ к порталу заблокирован")
