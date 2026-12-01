import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock

import pytest
import server
from auth import routers as auth_routes
from billing import routers as billing_routes
from core.security import SESSION_COOKIE, get_current_user_model
from database import User, get_session
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.fixture
def run_backend():
    def run(code, **settings):
        env = os.environ.copy()
        env["PYTHON_DOTENV_DISABLED"] = "1"
        for name, value in settings.items():
            if value is None:
                env.pop(name, None)
            else:
                env[name] = value
        return subprocess.run(
            [sys.executable, "-c", code],
            cwd=Path(server.__file__).parent,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    return run


@pytest.mark.parametrize("secret", [None, "", "x" * 31])
def test_backend_rejects_missing_or_short_secret(run_backend, secret):
    result = run_backend("import server", SECRET_KEY=secret)
    assert result.returncode != 0
    assert "RuntimeError: SECRET_KEY must be set and at least 32 characters long" in result.stderr


@pytest.mark.parametrize(
    ("environment", "debug", "origins", "allow_local"),
    [
        (None, None, None, False),
        ("production", "false", "https://preview.example.com,http://localhost:3000", False),
        ("production", None, "*", False),
        ("development", None, None, True),
        (None, "true", None, True),
    ],
)
def test_cors_preflights(run_backend, environment, debug, origins, allow_local):
    code = """
import json

from fastapi.testclient import TestClient

from server import app

client = TestClient(app)

def preflight(origin, method="PATCH", headers="Authorization, Content-Type, X-CSRF-Token"):
    return client.options("/api/me/profile", headers={
        "Origin": origin,
        "Access-Control-Request-Method": method,
        "Access-Control-Request-Headers": headers,
    }).status_code

print(json.dumps([
    preflight("https://remod3.ru"),
    preflight("https://www.remod3.ru"),
    preflight("https://preview.example.com"),
    preflight("https://remod3.ru", method="HEAD"),
    preflight("https://remod3.ru", headers="X-Unknown-Header"),
    preflight("http://localhost:3000"),
    preflight("http://127.0.0.1:3000"),
    preflight("http://localhost:5173"),
]))
"""
    result = run_backend(code, ENV=environment, DEBUG=debug, CORS_ORIGINS=origins, SECRET_KEY="x" * 32)
    assert result.returncode == 0, result.stderr
    preview_status = 200 if origins and "https://preview.example.com" in origins.split(",") else 400
    local_status = 200 if allow_local else 400
    assert json.loads(result.stdout.splitlines()[-1]) == [
        200, 200, preview_status, 400, 400, local_status, local_status, local_status,
    ]


@pytest.mark.parametrize("value", ["not-an-address", "10.0.0.1/24", "10.0.0.2,", "*", "::/0"])
def test_backend_rejects_invalid_proxy_configuration_on_startup(run_backend, value):
    result = run_backend(
        "from server import app; from fastapi.testclient import TestClient; TestClient(app).__enter__()",
        TRUSTED_PROXIES=value,
    )
    assert result.returncode != 0
    assert "Invalid TRUSTED_PROXIES entry" in result.stderr


def test_perimeter_verifies_host_before_using_forwarded_scheme_or_origin(run_backend):
    code = """
import json
from fastapi.testclient import TestClient
from server import app

def request(peer, host, origin):
    client = TestClient(app, base_url="http://" + host, client=(peer, 12345))
    return client.post("/api/auth/logout", headers={
        "Origin": origin, "X-Forwarded-Proto": "https", "X-Forwarded-Host": "untrusted.example",
    }).status_code

print(json.dumps([
    request("10.0.0.2", "api.example.com", "https://api.example.com"),
    request("203.0.113.8", "api.example.com", "https://api.example.com"),
    request("10.0.0.2", "untrusted.example", "https://untrusted.example"),
    request("10.0.0.2", "licensing.remod3.ru", "https://remod3.ru"),
    TestClient(app).get("/api/health", headers={"Host": "[::1]:8000"}).status_code,
]))
"""
    result = run_backend(code, TRUSTED_PROXIES="10.0.0.2", ALLOWED_HOSTS="api.example.com")
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.splitlines()[-1]) == [204, 403, 400, 204, 200]


def test_public_avatar_mount_sets_nosniff_and_sandbox(api):
    client, _ = api
    response = client.get("/uploads/avatars/missing.jpg")
    assert response.status_code == 404
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in response.headers["Content-Security-Policy"]


@pytest.fixture
def api(monkeypatch):
    session = AsyncMock(spec=AsyncSession)
    session.execute.return_value = Mock(scalar_one_or_none=Mock(return_value=None))
    monkeypatch.setitem(server.app.dependency_overrides, get_session, lambda: session)
    monkeypatch.setitem(
        server.app.dependency_overrides,
        get_current_user_model,
        lambda: SimpleNamespace(id="test-user"),
    )
    return TestClient(server.app), session


@pytest.mark.parametrize("claims", [{"email_verified": False}, {}, {"email_verified": "true"}])
def test_google_login_requires_verified_email(api, monkeypatch, claims):
    client, session = api
    verify = Mock(return_value={"sub": "google-test", "email": "user@example.com", **claims})
    monkeypatch.setattr(auth_routes, "GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setattr(auth_routes.google_id_token, "verify_oauth2_token", verify)
    to_thread = AsyncMock(wraps=auth_routes.asyncio.to_thread)
    monkeypatch.setattr(auth_routes.asyncio, "to_thread", to_thread)

    response = client.post("/api/auth/google", json={"credential": "test-credential"})

    assert response.status_code == 403
    to_thread.assert_awaited_once_with(verify, "test-credential", ANY, "test-client-id")
    verify.assert_called_once_with("test-credential", ANY, "test-client-id")
    session.execute.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.fixture
def google_identity(monkeypatch):
    claims = {"sub": "google-site-test", "email": "google-link@example.com", "email_verified": True}
    monkeypatch.setattr(auth_routes, "GOOGLE_CLIENT_ID", "test-client-id")
    monkeypatch.setattr(auth_routes.google_id_token, "verify_oauth2_token", Mock(return_value=claims))
    return claims


def test_google_link_requires_site_authentication_and_password(google_identity):
    origin = {"Origin": "https://remod3.ru"}
    password = "site-password"
    body = {"credential": "test-credential", "password": password}
    guest = TestClient(server.app, base_url="https://remod3.ru", client=("192.0.2.62", 12345))
    with TestClient(server.app, base_url="https://remod3.ru", client=("192.0.2.61", 12345)) as owner:
        created = owner.post("/api/auth/register", headers=origin, json={
            "username": "google-link-local", "email": "Google-Link@example.com", "password": password,
        })
        assert created.status_code == 200
        duplicate = guest.post("/api/auth/google", json={"credential": body["credential"]})
        assert duplicate.status_code == 409
        assert SESSION_COOKIE not in duplicate.cookies
        assert guest.post("/api/auth/google/link", json=body).status_code == 401
        assert owner.post("/api/auth/google/link", headers=origin, json={**body, "password": "other"}).status_code == 403
        assert owner.post("/api/auth/google/link", headers={"Origin": "https://other.example"},
                          json=body).status_code == 403

        email = google_identity["email"]
        google_identity["email"] = "other@example.com"
        assert owner.post("/api/auth/google/link", headers=origin, json=body).status_code == 409
        google_identity["email"] = email
        assert owner.get("/api/me/profile").json()["can_link_google"] is True
        assert owner.post("/api/auth/google/link", headers=origin, json=body).status_code == 204
        assert owner.get("/api/me/profile").json()["can_link_google"] is False
        linked = guest.post("/api/auth/google", json={"credential": body["credential"]})
        assert linked.status_code == 200
        assert linked.json() == created.json()
        assert "HttpOnly;" in linked.headers["set-cookie"]
        google_identity["sub"] = "different-google-identity"
        assert owner.post("/api/auth/google/link", headers=origin, json=body).status_code == 409
        assert guest.post("/api/auth/login", headers=origin, json={
            "username": "google-link-local", "password": password,
        }).json() == created.json()


def test_google_login_creates_account_and_reuses_subject(google_identity):
    email = "googlenew" * 7 + "@example.com"
    google_identity.update(sub="google-new-test", email=email, name="New User")
    with TestClient(server.app, base_url="https://remod3.ru", client=("192.0.2.63", 12345)) as client:
        created = client.post("/api/auth/google", json={"credential": "test-credential"})
        assert created.status_code == 200
        assert created.json()["user"]["email"] == email
        assert len(created.json()["user"]["username"]) <= 50
        assert set(created.json()) == {"user"}
        assert client.get("/api/me/profile").json()["display_name"] == "New User"
        assert client.get("/api/me/profile").json()["can_link_google"] is False
        google_identity["email"] = "changed@example.net"
        again = client.post("/api/auth/google", headers={"Origin": "https://remod3.ru"},
                            json={"credential": "test-credential"})
        assert again.status_code == 200
        assert again.json() == created.json()


def test_google_login_rate_limit_stops_identity_verification(google_identity):
    with TestClient(server.app, client=("192.0.2.64", 12345)) as client:
        google_identity["email_verified"] = False
        for _ in range(10):
            assert client.post("/api/auth/google", json={"credential": "test-credential"}).status_code == 403
        assert client.post("/api/auth/google", json={"credential": "test-credential"}).status_code == 429
    assert auth_routes.google_id_token.verify_oauth2_token.call_count == 10


def test_web_session_login_current_role_csrf_and_logout(api, monkeypatch):
    _, session = api
    monkeypatch.delitem(server.app.dependency_overrides, get_current_user_model)
    user = User(id="cookie-user", username="cookieuser", role="user", password_hash="test-hash")
    session.execute.return_value = Mock(scalar_one_or_none=Mock(return_value=user))
    monkeypatch.setattr(auth_routes, "verify_password", lambda *_: True)
    monkeypatch.setattr(auth_routes, "revoke_session", AsyncMock())
    origin = {"Origin": "https://remod3.ru"}
    login = {"username": "cookieuser", "password": "synthetic-password"}

    with TestClient(server.app, base_url="https://licensing.remod3.ru", client=("192.0.2.42", 12345)) as client:
        session_response = client.post("/api/auth/login", headers=origin, json=login)
        assert session_response.status_code == 200
        assert set(session_response.json()) == {"user"}
        cookie = session_response.headers["set-cookie"]
        assert all(flag in cookie for flag in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"))
        assert "Domain=" not in cookie
        assert session_response.headers["cache-control"] == "private, no-store"

        user.role = "admin"
        assert client.get("/api/auth/me").json()["role"] == "admin"
        assert client.post("/api/auth/logout", headers={"Origin": "https://untrusted.example"}).status_code == 403
        assert client.get("/api/auth/me").status_code == 200

        cleared = client.post("/api/auth/logout", headers=origin)
        assert cleared.status_code == 204
        assert "Max-Age=0" in cleared.headers["set-cookie"]
        assert client.get("/api/auth/me").status_code == 401
        assert client.post("/api/auth/login", headers={"Origin": "https://untrusted.example"}, json=login).status_code == 403


def test_registration_issues_cookie_without_returning_a_jwt(api, monkeypatch):
    client, session = api
    monkeypatch.setattr(auth_routes, "get_password_hash", lambda _: "test-hash")
    response = client.post("/api/auth/register", json={"username": "new-cookie-user", "password": "password123"})
    assert response.status_code == 200
    assert set(response.json()) == {"user"}
    assert SESSION_COOKIE in response.cookies
    session.commit.assert_awaited_once()


@pytest.mark.parametrize(
    ("path", "body", "provider", "required_lookups"),
    [
        ("/api/courses/course/purchase", {}, "yookassa_create_payment", 2),
        ("/api/courses/course/parts/part/purchase", {}, "yookassa_create_payment", 3),
        ("/api/donate", {"amount": 10}, "yookassa_create_payment", 0),
        ("/api/payments/webhook", {"object": {"id": "test-payment"}}, "yookassa_fetch_payment", 0),
    ],
)
def test_payment_errors_are_logged_and_hidden_from_clients(api, monkeypatch, caplog, path, body, provider, required_lookups):
    client, session = api
    if path == "/api/payments/webhook":
        client = TestClient(server.app, client=("185.71.76.10", 12345))
    payment_error = RuntimeError("synthetic internal provider error")
    payment = AsyncMock(side_effect=payment_error)
    monkeypatch.setattr(billing_routes, provider, payment)
    if required_lookups:
        item = SimpleNamespace(id="item", title="Test course", price=100, is_preview=False)
        session.execute.side_effect = [None, Mock(scalar_one_or_none=Mock(return_value=item))] + [
            Mock(scalar_one_or_none=Mock(return_value=None)) for _ in range(required_lookups - 1)
        ]

    response = client.post(path, json=body)

    assert response.status_code == 502
    assert response.json() == {"detail": "Payment provider temporarily unavailable"}
    payment.assert_awaited_once()
    assert any(record.exc_info and record.exc_info[1] is payment_error for record in caplog.records)
    if provider == "yookassa_create_payment":
        assert session.add.call_args.args[0].status == "cancelled"
