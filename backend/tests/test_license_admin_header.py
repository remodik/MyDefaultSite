from datetime import UTC, datetime

import pytest
from database import async_session_factory
from httpx import ASGITransport, AsyncClient
from license import routers
from license.models import License
from server import app

SECRET = "synthetic-license-admin-secret"

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def api(monkeypatch):
    monkeypatch.setenv("LICENSE_ADMIN_SECRET", SECRET)
    app.state.limiter.reset()
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="https://testserver") as client,
    ):
        yield client
    app.state.limiter.reset()


@pytest.mark.parametrize("secret", [None, "   "])
async def test_license_admin_secret_is_validated_at_startup(monkeypatch, secret):
    if secret is None:
        monkeypatch.delenv("LICENSE_ADMIN_SECRET")
    else:
        monkeypatch.setenv("LICENSE_ADMIN_SECRET", secret)
    with pytest.raises(RuntimeError, match="LICENSE_ADMIN_SECRET must be set"):
        async with app.router.lifespan_context(app):
            pytest.fail("Started without a license administration secret")


async def test_key_generation_requires_post_and_secret_header(api):
    assert (await api.get("/api/generate_key", params={"admin_secret": SECRET})).status_code == 405
    assert (await api.post("/api/generate_key", params={"admin_secret": SECRET})).status_code == 403
    assert (await api.post("/api/generate_key", headers={"X-Admin-Secret": "incorrect"})).status_code == 403

    headers = {"X-Admin-Secret": SECRET}
    generated = await api.post("/api/generate_key", headers=headers)
    assert generated.status_code == 200
    assert generated.headers["Cache-Control"] == "private, no-store"
    key = generated.json()["key"]

    assert (await api.get("/api/admin/licenses", params={"admin_secret": SECRET})).status_code == 403
    unused = await api.get("/api/admin/licenses", headers=headers, params={"used": "false"})
    assert unused.status_code == 200
    assert unused.headers["Cache-Control"] == "private, no-store"
    assert key in {license_row["key"] for license_row in unused.json()["items"]}
    used = await api.get("/api/admin/licenses", headers=headers, params={"used": "true"})
    assert used.status_code == 200
    assert key not in {license_row["key"] for license_row in used.json()["items"]}


async def test_admin_secret_header_is_allowed_by_cors(api):
    response = await api.options("/api/generate_key", headers={
        "Origin": "https://remod3.ru",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "x-admin-secret",
    })
    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Origin"] == "https://remod3.ru"
    allowed = response.headers["Access-Control-Allow-Headers"].lower().split(", ")
    assert "x-admin-secret" in allowed


async def test_generate_key_retries_after_unique_constraint_collision(api, monkeypatch):
    async with async_session_factory() as session:
        session.add(License(key="DUPE-TEST-0001"))
        await session.commit()

    candidates = iter(("DUPE-TEST-0001", "NEXT-TEST-0002"))
    monkeypatch.setattr(routers, "generate_license_key", lambda: next(candidates))
    response = await api.post("/api/generate_key", headers={"X-Admin-Secret": SECRET})
    assert response.status_code == 200
    assert response.json() == {"key": "NEXT-TEST-0002"}


async def test_list_licenses_counts_filtered_results_and_paginates(api):
    headers = {"X-Admin-Secret": SECRET}
    path = "/api/admin/licenses"
    initial = await api.get(path, headers=headers, params={"used": "false"})
    total_before = initial.json()["total"]
    created_at = datetime(2099, 1, 1, tzinfo=UTC)
    async with async_session_factory() as session:
        session.add_all([
            License(key="PAGE-TEST-0001", used=False, created_at=created_at),
            License(key="PAGE-TEST-0002", used=False, created_at=created_at),
            License(key="PAGE-TEST-0003", used=True, created_at=created_at),
        ])
        await session.commit()

    for offset, expected_key in enumerate(("PAGE-TEST-0002", "PAGE-TEST-0001")):
        response = await api.get(path, headers=headers, params={"used": "false", "limit": 1, "offset": offset})
        assert response.status_code == 200
        assert response.json()["total"] == total_before + 2
        assert [row["key"] for row in response.json()["items"]] == [expected_key]

    empty = await api.get(path, headers=headers, params={"used": "false", "offset": total_before + 2})
    assert empty.json() == {"total": total_before + 2, "items": []}
    beyond_range = await api.get(path, headers=headers, params={"used": "false", "offset": 10**20})
    assert beyond_range.json() == empty.json()
    assert (await api.get(path, headers=headers, params={"limit": 201})).status_code == 422
    assert (await api.get(path, headers=headers, params={"offset": -1})).status_code == 422


@pytest.mark.parametrize(("method", "path", "limit"), [
    ("POST", "/api/generate_key", 10),
    ("GET", "/api/admin/licenses", 30),
])
async def test_admin_rate_limits_count_invalid_secrets(api, monkeypatch, method, path, limit):
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/24")
    for attempt in range(limit + 1):
        response = await api.request(method, path, headers={"X-Forwarded-For": f"192.0.2.{attempt + 1}"})
        assert response.status_code == (403 if attempt < limit else 429)
