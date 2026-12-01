import asyncio
import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import server
from content import routers as content_routes
from database import get_session
from httpx import ASGITransport, AsyncClient
from licensing import security
from redis import Redis
from redis.exceptions import ConnectionError
from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.anyio
LOGIN = {"username": "test-user", "password": "synthetic-password"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize(
    ("path", "payload", "allowed", "initial_status"),
    [
        ("/api/auth/login", LOGIN, 5, 401),
        ("/api/auth/register", LOGIN, 3, 400),
        ("/api/auth/password-reset-request", {"email": "nobody@example.com"}, 3, 200),
        ("/api/contact", {"name": "Test", "email": "test@example.com", "subject": "Test", "message": "Test"}, 3, 503),
    ],
)
async def test_public_endpoints_limit_attempts_even_with_untrusted_forwarded_ip(
    monkeypatch, path, payload, allowed, initial_status,
):
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/24")
    monkeypatch.setenv("LOGIN_RATE_LIMIT", "10")
    monkeypatch.setenv("LOGIN_RATE_WINDOW", "300")
    monkeypatch.setattr(content_routes, "DISCORD_WEBHOOK_URL", "")
    session = AsyncMock(spec=AsyncSession)
    user = object() if path == "/api/auth/register" else None
    session.execute.return_value = Mock(
        scalar_one_or_none=Mock(return_value=user), scalars=Mock(return_value=Mock(all=Mock(return_value=[]))),
    )
    monkeypatch.setitem(server.app.dependency_overrides, get_session, lambda: session)

    transport = ASGITransport(app=server.app, client=("203.0.113.8", 12345))
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        for attempt in range(allowed):
            response = await client.post(path, json=payload, headers={"X-Forwarded-For": f"192.0.2.{attempt + 1}"})
            assert response.status_code == initial_status
        calls_before_limit = session.execute.await_count
        response = await client.post(path, json=payload, headers={"X-Forwarded-For": "192.0.2.200"})

    assert response.status_code == 429
    assert session.execute.await_count == calls_before_limit


async def test_production_startup_warns_when_counters_are_local(monkeypatch, caplog):
    @asynccontextmanager
    async def idle(_app):
        yield

    monkeypatch.setattr(server, "ENVIRONMENT", "production")
    monkeypatch.setattr(server, "vault_lifespan", idle)
    monkeypatch.setattr(server, "mcp_lifespan", idle)
    async with server.lifespan(server.app):
        assert "REDIS_URL is unset in production" in caplog.text


@pytest.mark.parametrize(("path", "payload"), [
    ("/api/auth/login", LOGIN),
    ("/api/auth/google", {"credential": "test-credential"}),
    ("/api/auth/password-reset", {"token": "unknown", "new_password": "updated-password"}),
    ("/api/v1/licensing/portal/login", {"license_key": "test-license-key"}),
    ("/api/contact", {"name": "Test", "email": "test@example.com", "subject": "Test", "message": "Test"}),
])
async def test_rate_limit_storage_failure_stops_protected_routes(monkeypatch, path, payload):
    err = ConnectionError("synthetic Redis failure")
    monkeypatch.setattr(server.app.state.limiter.limiter, "hit", Mock(side_effect=err))
    session = AsyncMock(spec=AsyncSession)
    monkeypatch.setitem(server.app.dependency_overrides, get_session, lambda: session)

    transport = ASGITransport(app=server.app, client=("203.0.113.9", 12345))
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.post(path, json=payload)
        health = await client.get("/api/health")
        logout = await client.post("/api/auth/logout")

    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert "synthetic Redis failure" not in response.text
    assert health.status_code == 200
    assert logout.status_code == 204
    session.execute.assert_not_awaited()


def test_unreachable_configured_redis_returns_retryable_error(tmp_path):
    worker = """
import json
from fastapi.testclient import TestClient
from server import app

client = TestClient(app)
response = client.post("/api/auth/login", json={"username": "demo", "password": "test-password"})
print(json.dumps([response.status_code, response.headers.get("Retry-After"), client.get("/api/health").status_code]))
"""
    env = {**os.environ, "REDIS_URL": f"redis+unix://{tmp_path / 'not-running.sock'}"}
    completed = subprocess.run(
        [sys.executable, "-c", worker], cwd=Path(server.__file__).parent,
        env=env, capture_output=True, text=True, timeout=15,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout.splitlines()[-1]) == [503, "5", 200]


async def test_local_monitor_evicts_old_and_inactive_keys(monkeypatch):
    clock = SimpleNamespace(now=10.0)
    monkeypatch.setattr(security, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(security, "_MAX_MEMORY_KEYS", 2)
    monkeypatch.setattr(security, "SCRAPE_MAX", 1)
    monkeypatch.setattr(security, "FAILURE_WINDOW", 2)
    monkeypatch.setattr(security, "MULTI_FP_WINDOW", 2)
    monitor = security.SecurityMonitor()

    for key in ("old", "current", "new"):
        await monitor.record_request(key)
        await monitor.record_request(key)

    assert await monitor.anomalies("old") == []
    assert dict(await monitor.anomalies("current"))["scrape_rate"]["count"] == 2
    await monitor.record_failure("current")
    await monitor.record_fingerprint("current", "device")
    clock.now += 3
    await monitor.record_request("current")
    assert not monitor._state["current"].failures
    assert not monitor._state["current"].fingerprints

    clock.now += max(security.RATE_LIMIT_WINDOW, security.SCRAPE_WINDOW, security.FAILURE_WINDOW, security.MULTI_FP_WINDOW) + 1
    assert await monitor.anomalies("current") == []
    assert not monitor._state


@pytest.fixture
def redis_url():
    binary = os.getenv("TEST_REDIS_SERVER") or shutil.which("redis-server")
    if not binary or os.name != "posix":
        pytest.skip("A local Redis server and Unix sockets are required")
    with TemporaryDirectory(prefix="rate-redis-") as directory:
        socket_path = Path(directory) / "redis.sock"
        process = subprocess.Popen(
            [binary, "--port", "0", "--unixsocket", str(socket_path), "--unixsocketperm", "700",
             "--save", "", "--appendonly", "no", "--dir", directory],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            with Redis(unix_socket_path=str(socket_path), socket_connect_timeout=1) as redis:
                deadline = time.monotonic() + 5
                while True:
                    try:
                        if socket_path.exists() and redis.ping():
                            break
                    except ConnectionError:
                        pass
                    if process.poll() is not None or time.monotonic() >= deadline:
                        pytest.fail("Temporary Redis did not start")
                    time.sleep(0.02)
            yield f"redis+unix://{socket_path}"
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def test_slowapi_and_security_monitor_share_counts_across_processes(redis_url):
    worker = """
import asyncio
import json
import os
import sys
from unittest.mock import AsyncMock, Mock

from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

import server
from database import get_session
from licensing.security import monitor

async def run():
    session = AsyncMock(spec=AsyncSession)
    session.execute.return_value = Mock(scalar_one_or_none=Mock(return_value=None))
    server.app.dependency_overrides[get_session] = lambda: session
    statuses = []
    async with AsyncClient(transport=ASGITransport(app=server.app), base_url='http://testserver') as client:
        for _ in range(3):
            response = await client.post('/api/auth/login', json={'username': 'test', 'password': 'synthetic'})
            statuses.append(response.status_code)
    for _ in range(2):
        await monitor.record_request('test-license')
        await monitor.record_failure('test-license')
        await monitor.record_fingerprint('test-license', sys.argv[1])
    anomalies = dict(await monitor.anomalies('test-license'))
    limited = await monitor.over_rate_limit('test-license')
    print(json.dumps([os.getpid(), statuses, anomalies, limited]))
    await monitor.close()

asyncio.run(run())
"""
    env = {
        **os.environ,
        "PYTHON_DOTENV_DISABLED": "1",
        "REDIS_URL": redis_url,
        "LOGIN_RATE_LIMIT": "10",
        "LOGIN_RATE_WINDOW": "300",
        "LICENSING_RATE_LIMIT_MAX": "2",
        "LICENSING_RATE_LIMIT_WINDOW": "30",
        "LICENSING_SCRAPE_MAX": "2",
        "LICENSING_SCRAPE_WINDOW": "30",
        "LICENSING_FAILURE_MAX": "2",
        "LICENSING_FAILURE_WINDOW": "30",
        "LICENSING_MULTI_FP_MAX": "2",
        "LICENSING_MULTI_FP_WINDOW": "30",
    }
    results = []
    for fingerprint in ("first-device", "second-device"):
        completed = subprocess.run(
            [sys.executable, "-c", worker, fingerprint], cwd=Path(server.__file__).parent,
            env=env, capture_output=True, text=True, timeout=30,
        )
        assert completed.returncode == 0, completed.stderr
        results.append(json.loads(completed.stdout.splitlines()[-1]))

    first, second = results
    assert first[0] != second[0]
    assert first[1:] == [[401, 401, 401], {}, False]
    assert second[1:] == [[401, 401, 429], {
        "scrape_rate": {"count": 4, "window_s": 30},
        "repeated_failures": {"count": 4, "window_s": 30},
        "multi_fingerprint": {"fingerprints": 2, "window_s": 30},
    }, True]


async def test_redis_windows_expire_and_reset_for_all_workers(redis_url, monkeypatch):
    for name in ("RATE_LIMIT_WINDOW", "SCRAPE_WINDOW", "FAILURE_WINDOW", "MULTI_FP_WINDOW"):
        monkeypatch.setattr(security, name, 1)
    first = security.SecurityMonitor(redis_url)
    second = security.SecurityMonitor(redis_url)
    keys = [first._redis_key("license", kind) for kind in ("requests", "failures", "fingerprints")]
    try:
        with Redis.from_url(redis_url.replace("redis+unix://", "unix://", 1)) as redis:
            await first.record_request("license")
            await first.record_failure("license")
            await second.record_fingerprint("license", "device")
            assert all(0 < redis.pttl(key) <= 1000 for key in keys)
            await asyncio.sleep(1.05)
            assert redis.exists(*keys) == 0

            await first.record_request("license")
            await first.record_failure("license")
            await second.record_fingerprint("license", "device")
            await second.reset("license")
            assert redis.exists(*keys) == 0
    finally:
        await first.close()
        await second.close()
