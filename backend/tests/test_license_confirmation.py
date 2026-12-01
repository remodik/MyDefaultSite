import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from database import async_session_factory
from httpx import ASGITransport, AsyncClient
from license import routers
from license.models import License, LicenseLog
from license.utils import dt_to_ms, sign_response, verify_offline_token
from server import app
from sqlalchemy import func, select

pytestmark = pytest.mark.anyio

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
HWID = "known-device-id"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def api(monkeypatch):
    monkeypatch.setattr(routers, "utc_now", lambda: NOW)
    app.state.limiter.reset()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://testserver") as client:
        yield client
    app.state.limiter.reset()


@pytest.mark.parametrize(("key", "expires_at"), [
    ("EXPR-TEST-0001", None),
    ("EXPR-TEST-0002", NOW),
    ("EXPR-TEST-0003", NOW - timedelta(seconds=1)),
])
async def test_used_license_refuses_expiration_at_or_before_now(api, key, expires_at):
    activated_at = NOW - timedelta(days=31)
    async with async_session_factory() as session:
        session.add(License(
            key=key, used=True, hwid=HWID, activated_at=activated_at,
            expires_at=expires_at, offline_token="previous-token",
        ))
        await session.commit()

    response = await api.post("/api/confirm", json={"code": key, "hwid": HWID})
    assert response.status_code == 403
    assert response.json() == {"detail": "Лицензия истекла"}
    async with async_session_factory() as session:
        license_row = await session.scalar(select(License).where(License.key == key))
        assert license_row.expires_at == expires_at
        assert license_row.activated_at == activated_at
        assert license_row.offline_token == "previous-token"


async def test_confirm_reissues_token_without_renewing_active_license(api):
    key = "USED-TEST-0001"
    hwid = f"{HWID}|v2"
    activated_at = NOW - timedelta(days=20)
    expires_at = NOW + timedelta(days=10)
    async with async_session_factory() as session:
        session.add(License(
            key=key, used=True, hwid=hwid, activated_at=activated_at,
            expires_at=expires_at,
        ))
        await session.commit()

    response = await api.post("/api/confirm", json={"code": key.lower(), "hwid": f" {hwid} "})
    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert data["expiresAt"] == dt_to_ms(expires_at)
    assert data["signature_version"] == 2
    assert data["sign"] == sign_response(data)
    assert verify_offline_token(hwid, data["expiresAt"], data["offlineToken"], license_key=key)
    async with async_session_factory() as session:
        license_row = await session.scalar(select(License).where(License.key == key))
        assert license_row.activated_at == activated_at
        assert license_row.expires_at == expires_at
        assert license_row.offline_token == data["offlineToken"]


async def test_concurrent_confirm_claims_unused_key_once(api):
    key = "RACE-TEST-0001"
    expires_at = NOW + timedelta(days=60)
    devices = [HWID, "another-device-id"]
    async with async_session_factory() as session:
        session.add(License(key=key, expires_at=expires_at))
        await session.commit()

    responses = await asyncio.gather(*[
        api.post("/api/confirm", json={"code": key, "hwid": hwid}) for hwid in devices
    ])
    assert sorted(response.status_code for response in responses) == [200, 403]
    winner = next(i for i, response in enumerate(responses) if response.status_code == 200)
    data = responses[winner].json()
    assert data["expiresAt"] == dt_to_ms(expires_at)
    assert verify_offline_token(devices[winner], data["expiresAt"], data["offlineToken"], license_key=key)
    async with async_session_factory() as session:
        license_row = await session.scalar(select(License).where(License.key == key))
        assert license_row.used and license_row.hwid == devices[winner]
        assert license_row.activated_at == NOW
        assert license_row.expires_at == expires_at
        assert license_row.offline_token == data["offlineToken"]
        log_count = await session.scalar(select(func.count()).select_from(LicenseLog).where(
            LicenseLog.key == key, LicenseLog.event == "confirm_ok",
        ))
        assert log_count == 1


async def test_unknown_license_attempts_do_not_write_audit_rows(api, monkeypatch):
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/24")
    unknown_hwid = "unknown-device-id"
    for path in ("/api/activate", "/api/confirm"):
        response = await api.post(path, json={"code": "NONE-TEST-0001", "hwid": unknown_hwid})
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is False
        assert data["signature_version"] == 2
        assert data["sign"] == sign_response(data)
    for attempt in range(6):
        response = await api.post("/api/check", json={"hwid": unknown_hwid}, headers={
            "X-Forwarded-For": f"192.0.2.{attempt + 1}",
        })
        assert response.status_code == (200 if attempt < 5 else 429)
        if attempt < 5:
            data = response.json()
            assert data["valid"] is False
            assert "expires_at" not in data
            assert data["signature_version"] == 2
            assert data["sign"] == sign_response(data)

    async with async_session_factory() as session:
        assert await session.scalar(select(func.count()).select_from(LicenseLog).where(
            LicenseLog.hwid == unknown_hwid,
        )) == 0
