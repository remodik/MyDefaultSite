import uuid
from datetime import timedelta

import jwt
import pytest
from core.security import (
    ALGORITHM,
    PORTAL_SESSION_COOKIE,
    SECRET_KEY,
    create_access_token,
)
from core.time import utc_now
from database import User, async_session_factory
from httpx import ASGITransport, AsyncClient
from licensing.crypto import generate_license_key, hash_license_key
from licensing.deps import PORTAL_TOKEN_TYPE, create_portal_token
from licensing.models import LicClient, LicLicense, LicProject
from server import app

PORTAL = "/api/v1/licensing/portal"
ADMIN = "/api/v1/licensing/admin"

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def account():
    admin_id = str(uuid.uuid4())
    key = generate_license_key()
    async with async_session_factory() as session:
        customer = LicClient(name="Portal client")
        project = LicProject(name="Portal project", slug=f"portal-{admin_id}")
        session.add_all([User(id=admin_id, username=admin_id, role="admin"), customer, project])
        await session.flush()
        session.add(
            LicLicense(client_id=customer.id, project_id=project.id, key_hash=hash_license_key(key), key_last4=key[-4:])
        )
        await session.commit()

    transport = ASGITransport(app=app, client=("192.0.2.34", 12345))
    async with AsyncClient(transport=transport, base_url="https://testserver") as client:
        yield client, customer.id, key, bearer(create_access_token({"sub": admin_id}))


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


async def sign_in(client, key):
    response = await client.post(f"{PORTAL}/login", json={"license_key": key})
    assert response.status_code == 200
    token = response.cookies[PORTAL_SESSION_COOKIE]
    client.cookies.clear()
    return token


async def test_blocked_client_cannot_access_portal_or_sign_in(account):
    client, customer_id, key, admin_headers = account
    token = await sign_in(client, key)
    cookie = {"Cookie": f"{PORTAL_SESSION_COOKIE}={token}"}
    assert (await client.get(f"{PORTAL}/me", headers=cookie)).status_code == 200

    endpoint = f"{ADMIN}/clients/{customer_id}"
    blocked = await client.patch(endpoint, headers=admin_headers, json={"is_active": False})
    assert blocked.status_code == 200
    assert blocked.json()["is_active"] is False
    assert (await client.get(f"{PORTAL}/me", headers=cookie)).status_code == 403
    login = await client.post(f"{PORTAL}/login", json={"license_key": key})
    assert login.status_code == 403
    assert PORTAL_SESSION_COOKIE not in login.cookies

    assert (await client.patch(endpoint, headers=admin_headers, json={"is_active": True})).status_code == 200
    assert (await client.get(f"{PORTAL}/me", headers=cookie)).status_code == 401
    new_token = await sign_in(client, key)
    assert (await client.get(f"{PORTAL}/me", headers=bearer(new_token))).status_code == 200


async def test_admin_can_revoke_portal_sessions_for_an_active_client(account):
    client, customer_id, key, admin_headers = account
    token = await sign_in(client, key)
    me = f"{PORTAL}/me"
    original = await client.get(me, headers=bearer(token))
    assert original.status_code == 200
    assert original.headers["Cache-Control"] == "private, no-store"

    endpoint = f"{ADMIN}/clients/{customer_id}"
    assert (await client.patch(endpoint, headers=admin_headers, json={"is_active": True})).status_code == 200
    assert (await client.get(me, headers=bearer(token))).status_code == 200

    revoked = await client.patch(endpoint, headers=admin_headers, json={"revoke_portal_sessions": True})
    assert revoked.status_code == 200
    assert revoked.json()["is_active"] is True
    assert (await client.get(me, headers=bearer(token))).status_code == 401
    assert (await client.get(me, headers=bearer(await sign_in(client, key)))).status_code == 200


async def test_portal_logout_leaves_other_client_sessions_active(account):
    client, _, key, _ = account
    first = await sign_in(client, key)
    second = await sign_in(client, key)
    assert first != second
    cookie = {"Cookie": f"{PORTAL_SESSION_COOKIE}={first}", "Origin": "https://testserver"}
    response = await client.post(f"{PORTAL}/logout", headers=cookie)
    assert response.status_code == 204
    assert "Max-Age=0" in response.headers["set-cookie"]
    assert (await client.get(f"{PORTAL}/me", headers=bearer(first))).status_code == 401
    assert (await client.get(f"{PORTAL}/me", headers=bearer(second))).status_code == 200


async def test_legacy_token_without_version_requires_sign_in(account):
    client, customer_id, _, _ = account
    token = jwt.encode(
        {"sub": str(customer_id), "typ": PORTAL_TOKEN_TYPE, "exp": utc_now() + timedelta(hours=1)},
        SECRET_KEY,
        algorithm=ALGORITHM,
    )
    assert (await client.get(f"{PORTAL}/me", headers=bearer(token))).status_code == 401


async def test_token_stays_revoked_if_client_id_is_reused():
    async with async_session_factory() as session:
        original = LicClient(name="Original account")
        session.add(original)
        await session.flush()
        customer_id = original.id
        token = create_portal_token(customer_id, original.token_version)
        await session.commit()
        await session.delete(original)
        await session.commit()
        session.add(LicClient(id=customer_id, name="Replacement account"))
        await session.commit()

    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://testserver") as client:
        assert (await client.get(f"{PORTAL}/me", headers=bearer(token))).status_code == 401
