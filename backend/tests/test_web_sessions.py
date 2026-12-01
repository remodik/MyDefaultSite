import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
from auth import routers as auth_routes
from core.security import (
    SESSION_COOKIE,
    create_access_token,
    get_password_hash,
    token_digest,
)
from core.time import utc_now
from database import PasswordReset, User, async_session_factory
from httpx import ASGITransport, AsyncClient
from server import app
from sqlalchemy import select

pytestmark = pytest.mark.anyio
PASSWORD = "current-test-password"
NEW_PASSWORD = "updated-test-password"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def account():
    user_id = str(uuid4())
    email = f"{user_id.upper()}@example.com"
    async with async_session_factory() as session:
        session.add(User(id=user_id, username=user_id, email=email, password_hash=get_password_hash(PASSWORD)))
        await session.commit()
    return user_id, email


async def login(client, user_id, password=PASSWORD):
    response = await client.post("/api/auth/login", json={"username": user_id, "password": password})
    assert response.status_code == 200
    cookie = response.cookies[SESSION_COOKIE]
    client.cookies.clear()
    return cookie


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


async def test_logout_revokes_only_the_current_web_session(account):
    user_id, _ = account
    transport = ASGITransport(app=app, client=("192.0.2.71", 12345))
    async with AsyncClient(transport=transport, base_url="https://remod3.ru") as client:
        first = await login(client, user_id)
        second = await login(client, user_id)
        assert first != second
        cookie = {"Cookie": f"{SESSION_COOKIE}={first}", "Origin": "https://remod3.ru"}
        response = await client.post("/api/auth/logout", headers=cookie)
        assert response.status_code == 204
        assert "Max-Age=0" in response.headers["set-cookie"]
        assert (await client.get("/api/auth/me", headers=bearer(first))).status_code == 401
        assert (await client.get("/api/auth/me", headers=bearer(second))).status_code == 200
        assert (await client.post("/api/auth/logout", headers=bearer(first))).status_code == 204


async def test_password_reset_hashes_new_codes_and_revokes_all_web_sessions(account, monkeypatch):
    user_id, email = account
    sent = []

    async def send(recipient, token):
        assert recipient == email
        sent.append(token)
        return True

    monkeypatch.setattr(auth_routes, "send_reset_link_email", send)
    transport = ASGITransport(app=app, client=("192.0.2.72", 12345))
    async with AsyncClient(transport=transport, base_url="https://remod3.ru") as client:
        first = await login(client, user_id)
        second = await login(client, user_id)
        legacy = create_access_token({"sub": user_id})
        assert (await client.get("/api/auth/me", headers=bearer(legacy))).status_code == 200
        for _ in range(2):
            assert (await client.post("/api/auth/password-reset-request", json={"email": email.lower()})).status_code == 200
        async with async_session_factory() as session:
            codes = await session.scalars(select(PasswordReset.code).where(PasswordReset.user_id == user_id))
            assert set(codes) == {"sha256:" + token_digest(token) for token in sent}

            expired = "expired-test-code"
            session.add(PasswordReset(
                id=str(uuid4()), user_id=user_id, code="sha256:" + token_digest(expired),
                expires_at=utc_now() - timedelta(seconds=1), used=False,
            ))
            await session.commit()
        verify = "/api/auth/password-reset/verify"
        reset = "/api/auth/password-reset"
        assert (await client.get(verify, params={"token": expired})).status_code == 400
        assert (await client.post(reset, json={"token": expired, "new_password": NEW_PASSWORD})).status_code == 400
        assert (await client.get(verify, params={"token": sent[0]})).status_code == 200

        payload = {"token": sent[0], "new_password": NEW_PASSWORD}
        responses = await asyncio.gather(client.post(reset, json=payload), client.post(reset, json=payload))
        assert sorted(response.status_code for response in responses) == [200, 400]
        for token in sent:
            assert (await client.get(verify, params={"token": token})).status_code == 400
        assert (await client.get("/api/auth/me", headers=bearer(first))).status_code == 401
        assert (await client.get("/api/auth/me", headers=bearer(second))).status_code == 401
        assert (await client.get("/api/auth/me", headers=bearer(legacy))).status_code == 401
        assert (await client.get("/api/auth/me", headers=bearer(await login(client, user_id, NEW_PASSWORD)))).status_code == 200


async def test_admin_password_reset_revokes_existing_sessions(account):
    user_id, _ = account
    admin_id = str(uuid4())
    async with async_session_factory() as session:
        session.add(User(id=admin_id, username=admin_id, role="admin"))
        await session.commit()
    transport = ASGITransport(app=app, client=("192.0.2.74", 12345))
    async with AsyncClient(transport=transport, base_url="https://remod3.ru") as client:
        old = await login(client, user_id)
        response = await client.post(f"/api/admin/reset-password/{user_id}",
                                     headers=bearer(create_access_token({"sub": admin_id})))
        assert response.status_code == 200
        assert (await client.get("/api/auth/me", headers=bearer(old))).status_code == 401
        temporary_password = response.json()["message"].removeprefix("Password reset to ")
        assert len(temporary_password) == 20
        await login(client, user_id, temporary_password)


@pytest.mark.parametrize(("method", "path", "limit"), [
    ("GET", "/api/auth/password-reset/verify?token=unknown", 15),
    ("POST", "/api/auth/password-reset", 5),
])
async def test_reset_routes_rate_limit(method, path, limit):
    transport = ASGITransport(app=app, client=("192.0.2.73", 12345))
    async with AsyncClient(transport=transport, base_url="https://remod3.ru") as client:
        args = {"json": {"token": "unknown", "new_password": NEW_PASSWORD}} if method == "POST" else {}
        for _ in range(limit):
            assert (await client.request(method, path, **args)).status_code == 400
        assert (await client.request(method, path, **args)).status_code == 429
