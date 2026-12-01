import uuid

import pytest
from core.security import SESSION_COOKIE, create_access_token
from database import User, async_session_factory
from httpx import ASGITransport, AsyncClient
from server import app


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.parametrize("suffix", ["", "/raw"], ids=["metadata", "html"])
async def test_draft_is_visible_only_to_admin(suffix):
    admin_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with async_session_factory() as session:
        session.add_all([
            User(id=admin_id, username=admin_id, role="admin"),
            User(id=user_id, username=user_id, role="user"),
        ])
        await session.commit()

    admin_token = create_access_token({"sub": admin_id})
    user_token = create_access_token({"sub": user_id})
    admin_cookie = {"Cookie": f"{SESSION_COOKIE}={admin_token}"}
    html = "<!doctype html><h1>Draft HTML</h1>"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://testserver") as client:
        created = await client.post(
            "/api/works",
            headers={**admin_cookie, "Origin": "https://testserver"},
            data={"title": "Draft", "slug": f"draft-{admin_id}", "is_published": "false"},
            files={"file": ("draft.html", html, "text/html")},
        )
        assert created.status_code == 200
        endpoint = f"/api/works/{created.json()['slug']}{suffix}"

        for headers in ({}, {"Cookie": f"{SESSION_COOKIE}={user_token}"}, {"Authorization": f"Bearer {user_token}"}):
            denied = await client.get(endpoint, headers=headers)
            assert denied.status_code == 404
            assert denied.headers["Cache-Control"] == "private, no-store"

        for headers in (admin_cookie, {"Authorization": f"Bearer {admin_token}"}):
            allowed = await client.get(endpoint, headers=headers)
            assert allowed.status_code == 200
            assert allowed.headers["Cache-Control"] == "private, no-store"
            if suffix:
                assert allowed.text == html
                assert allowed.headers["Content-Security-Policy"].startswith("sandbox;")
            else:
                assert allowed.json()["title"] == "Draft"
                assert allowed.json()["is_published"] is False
