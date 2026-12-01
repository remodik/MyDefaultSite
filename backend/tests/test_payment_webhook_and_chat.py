from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import payments
import pytest
import server
import uvicorn
from automute.models import AutoMutePurchase
from chat import routers as chat_routes
from core.security import SESSION_COOKIE, create_access_token
from database import Donation, Purchase, get_session
from fastapi.testclient import TestClient
from fastapi.websockets import WebSocketDisconnect
from sqlalchemy.ext.asyncio import AsyncSession

WEBHOOK_PATH = "/api/payments/webhook"
CHAT_PATH = "/api/ws/chat"
YOOKASSA_IP = "185.71.76.10"
PAYMENT_ID = "test-payment"
RECORD_ID = "a0f948b6-8350-4d15-9c21-f742a6df2f22"


@pytest.fixture
def webhook(monkeypatch):
    session = AsyncMock(spec=AsyncSession)
    provider = AsyncMock(return_value={"id": PAYMENT_ID, "status": "pending"})
    monkeypatch.setitem(server.app.dependency_overrides, get_session, lambda: session)
    monkeypatch.setattr(payments, "_request", provider)
    return session, provider


def deliver_webhook(client, **kwargs):
    return client.post(WEBHOOK_PATH, json={"event": "payment.succeeded", "object": {"id": PAYMENT_ID}}, **kwargs)


@pytest.mark.parametrize(
    ("peer", "forwarded_for", "expected"),
    [
        ("203.0.113.8", None, 403),
        ("203.0.113.8", YOOKASSA_IP, 403),
        ("10.0.0.3", f"{YOOKASSA_IP}, 203.0.113.8, 10.0.0.2", 403),
        ("10.0.0.3", f"{YOOKASSA_IP}, 10.0.0.2", 200),
        ("10.0.0.3", f"{YOOKASSA_IP}, malformed, 10.0.0.2", 403),
        ("10.0.0.3", None, 403),
        ("10.0.0.3", "10.0.0.2", 403),
        (YOOKASSA_IP, None, 200),
        ("::ffff:185.71.76.10", None, 200),
        ("2a02:5180::1234", None, 200),
    ],
)
def test_webhook_checks_sender_ip_with_trusted_proxy_chain(webhook, monkeypatch, peer, forwarded_for, expected):
    session, provider = webhook
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.2,10.0.0.3")
    config = uvicorn.Config(server.app, interface="asgi3", log_config=None, proxy_headers=False)
    config.load()
    client = TestClient(config.loaded_app, client=(peer, 12345))
    headers = {"X-Forwarded-For": forwarded_for} if forwarded_for else {}

    response = deliver_webhook(client, headers=headers)

    assert response.status_code == expected
    if expected == 403:
        provider.assert_not_awaited()
        session.execute.assert_not_awaited()
    else:
        provider.assert_awaited_once_with("GET", f"/payments/{PAYMENT_ID}")


def test_webhook_rejects_ip_from_earlier_proxy_middleware(webhook):
    session, provider = webhook
    response = deliver_webhook(TestClient(server.app, client=(YOOKASSA_IP, 0)))
    assert response.status_code == 403
    provider.assert_not_awaited()
    session.execute.assert_not_awaited()


@pytest.mark.parametrize(
    ("model", "kind", "id_key", "amount"),
    [
        (Purchase, "course", "purchase_id", {"value": "100.01", "currency": "RUB"}),
        (Purchase, "course_part", "purchase_id", {"value": "100.00", "currency": "USD"}),
        (Donation, "donation", "donation_id", {"value": "100.00", "currency": "USD"}),
        (Donation, "donation", "donation_id", {"value": "sNaN", "currency": "RUB"}),
        (AutoMutePurchase, "automute", "purchase_id", {"value": "1.00", "currency": "RUB"}),
    ],
)
def test_webhook_refuses_to_complete_payment_with_wrong_amount_or_currency(webhook, caplog, model, kind, id_key, amount):
    session, provider = webhook
    record = model(id=RECORD_ID, status="pending", amount=100, yookassa_payment_id=PAYMENT_ID)
    session.get.return_value = record
    provider.return_value = {
        "id": PAYMENT_ID,
        "status": "succeeded",
        "paid": True,
        "metadata": {"kind": kind, id_key: RECORD_ID},
        "amount": amount,
    }

    response = deliver_webhook(TestClient(server.app, client=(YOOKASSA_IP, 12345)))

    assert response.status_code == 200
    assert response.json()["reason"] == "payment_amount_mismatch"
    assert "amount or currency mismatch" in caplog.text
    assert record.status == "pending"
    session.add.assert_not_called()
    session.commit.assert_not_awaited()


@pytest.mark.parametrize(
    ("model", "kind", "id_key"),
    [(Purchase, "course", "purchase_id"), (Donation, "donation", "donation_id")],
)
@pytest.mark.parametrize(("payment_status", "expected_status"), [("succeeded", "completed"), ("canceled", "cancelled")])
def test_webhook_looks_up_canonical_uuid_string(webhook, model, kind, id_key, payment_status, expected_status):
    session, provider = webhook
    record = model(id=RECORD_ID, status="pending", amount=100, yookassa_payment_id=PAYMENT_ID)
    session.get.return_value = record
    provider.return_value = {
        "id": PAYMENT_ID,
        "status": payment_status,
        "paid": payment_status == "succeeded",
        "metadata": {"kind": kind, id_key: RECORD_ID.upper()},
        "amount": {"value": "100.00", "currency": "RUB"},
    }

    response = deliver_webhook(TestClient(server.app, client=(YOOKASSA_IP, 12345)))

    assert response.status_code == 200
    assert response.json()["kind"] == kind
    session.get.assert_awaited_once_with(model, RECORD_ID, with_for_update=True)
    assert record.status == expected_status
    session.commit.assert_awaited_once()


@pytest.mark.parametrize("bad_id", ["123", 123, [], None])
def test_webhook_acknowledges_invalid_metadata_id_without_querying_db(webhook, bad_id):
    session, provider = webhook
    provider.return_value = {
        "id": PAYMENT_ID,
        "status": "succeeded",
        "paid": True,
        "metadata": {"kind": "course", "purchase_id": bad_id},
        "amount": {"value": "100.00", "currency": "RUB"},
    }

    response = deliver_webhook(TestClient(server.app, client=(YOOKASSA_IP, 12345)))

    assert response.status_code == 200
    assert response.json()["reason"] == "invalid_record_id"
    session.get.assert_not_awaited()


@pytest.fixture
def chat_session(monkeypatch):
    session = AsyncMock(spec=AsyncSession)
    session.execute.return_value = Mock(scalar_one_or_none=Mock(return_value=None))
    context = AsyncMock()
    context.__aenter__.return_value = session
    factory = Mock(return_value=context)
    monkeypatch.setattr(chat_routes, "async_session_factory", factory)
    return session, factory


@pytest.mark.parametrize("credentials", ["missing", "query-only", "protocol-only", "malformed", "expired", "untrusted-origin"])
def test_chat_rejects_bad_credentials_before_accept(chat_session, credentials):
    _, factory = chat_session
    params = {}
    protocols = ["chat"]
    headers = {"Origin": "https://remod3.ru"}
    if credentials == "query-only":
        params["token"] = create_access_token({"sub": "chat-user"})
    elif credentials == "protocol-only":
        protocols.append(create_access_token({"sub": "chat-user"}))
    elif credentials == "malformed":
        headers["Cookie"] = f"{SESSION_COOKIE}=malformed"
    elif credentials in {"expired", "untrusted-origin"}:
        expires = timedelta(minutes=-1) if credentials == "expired" else timedelta(minutes=5)
        token = create_access_token({"sub": "chat-user"}, expires_delta=expires)
        headers["Cookie"] = f"{SESSION_COOKIE}={token}"
        if credentials == "untrusted-origin":
            headers["Origin"] = "https://untrusted.example"

    with pytest.raises(WebSocketDisconnect) as error:
        with TestClient(server.app).websocket_connect(CHAT_PATH, params=params, headers=headers, subprotocols=protocols):
            pytest.fail("Unauthorised WebSocket was accepted")

    assert error.value.code == 1008
    factory.assert_not_called()


def test_chat_checks_that_user_exists_before_accept(chat_session):
    session, _ = chat_session
    token = create_access_token({"sub": "missing-user"})

    with pytest.raises(WebSocketDisconnect) as error:
        with TestClient(server.app).websocket_connect(CHAT_PATH, subprotocols=["chat"], headers={
            "Origin": "https://remod3.ru", "Cookie": f"{SESSION_COOKIE}={token}",
        }):
            pytest.fail("WebSocket for an unknown user was accepted")

    assert error.value.code == 1008
    session.execute.assert_awaited_once()


def test_chat_accepts_valid_token_and_selects_only_chat_subprotocol(chat_session):
    session, _ = chat_session
    user = SimpleNamespace(username="alice")
    session.execute.side_effect = [
        Mock(scalar_one_or_none=Mock(return_value=user)),
        Mock(scalars=Mock(return_value=Mock(all=Mock(return_value=[])))),
    ]
    token = create_access_token({"sub": "chat-user"})

    with TestClient(server.app).websocket_connect(CHAT_PATH, subprotocols=["chat"], headers={
        "Origin": "https://remod3.ru", "Cookie": f"{SESSION_COOKIE}={token}",
    }) as socket:
        assert socket.accepted_subprotocol == "chat"
        assert socket.receive_json() == {"type": "history", "messages": []}
