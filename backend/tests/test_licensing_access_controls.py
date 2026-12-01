import uuid
from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest
from core.security import create_access_token
from core.time import utc_now
from database import User, async_session_factory, engine
from httpx import ASGITransport, AsyncClient
from licensing import admin_routes, crypto, portal_routes, service
from licensing.deps import create_portal_token
from licensing.models import (
    LicAccessLog,
    LicClient,
    LicLicense,
    LicModuleOverride,
    LicProject,
    LicProjectFile,
    LicSecurityFlag,
)
from server import app
from sqlalchemy import event, select

ADMIN = "/api/v1/licensing/admin"
PORTAL = "/api/v1/licensing/portal"
PROJECT = "/api/v1/project"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def license_account():
    admin_id = str(uuid.uuid4())
    key = crypto.generate_license_key()
    async with async_session_factory() as session:
        customer = LicClient(name="Project client")
        project = LicProject(name="Project", slug=f"project-{admin_id}")
        session.add_all([User(id=admin_id, username=admin_id, role="admin"), customer, project])
        await session.flush()
        license_row = LicLicense(
            client_id=customer.id, project_id=project.id, mode="local",
            key_hash=crypto.hash_license_key(key), key_last4=key[-4:],
        )
        session.add(license_row)
        await session.commit()

    return SimpleNamespace(
        client_id=customer.id,
        license_id=license_row.id,
        project_id=project.id,
        payload={"license_key": key, "project_slug": project.slug},
        admin_headers={"Authorization": f"Bearer {create_access_token({'sub': admin_id})}"},
        portal_headers={"Authorization": f"Bearer {create_portal_token(customer.id, customer.token_version)}"},
    )


@pytest.fixture
async def api():
    async with AsyncClient(
        transport=ASGITransport(app=app, client=("192.0.2.44", 12345)), base_url="https://testserver",
    ) as client:
        yield client


async def update_license(license_id, **changes):
    async with async_session_factory() as session:
        license_row = await session.get(LicLicense, license_id)
        for key, value in changes.items():
            setattr(license_row, key, value)
        await session.commit()


@pytest.mark.parametrize("fingerprint", [None, "", "different"])
@pytest.mark.parametrize("status", ["active", "unlocked"])
def test_fingerprint_binding_requires_matching_value(fingerprint, status):
    license_row = LicLicense(status=status, hardware_fingerprint="bound")
    assert service.validity_reason(license_row, now=utc_now(), fingerprint=fingerprint) == "fingerprint_mismatch"
    assert service.validity_reason(license_row, now=utc_now(), fingerprint="bound") is None


@pytest.mark.anyio
@pytest.mark.parametrize("fingerprint", [None, ""])
async def test_empty_fingerprint_denied_on_fetch_and_validation(api, license_account, fingerprint):
    await update_license(license_account.license_id, hardware_fingerprint="bound")
    payload = {**license_account.payload, "hardware_fingerprint": fingerprint}
    assert (await api.post(f"{PROJECT}/fetch", json=payload)).status_code == 403
    result = await api.post(f"{PROJECT}/validate", json=payload)
    assert result.status_code == 200
    assert result.json()["valid"] is False


@pytest.mark.anyio
@pytest.mark.parametrize(("mode", "path"), [
    ("remote", "fetch"), ("local", "execute"), (None, "fetch"), (None, "execute"),
])
async def test_license_mode_denies_other_delivery_routes(api, license_account, mode, path):
    await update_license(license_account.license_id, mode=mode, status="unlocked")
    payload = {**license_account.payload, "entrypoint": "module.answer"}
    assert (await api.post(f"{PROJECT}/{path}", json=payload)).status_code == 403


@pytest.mark.anyio
async def test_admin_can_assign_remote_mode_and_execute(api, license_account):
    endpoint = f"{ADMIN}/licenses/{license_account.license_id}/mode"
    mode = await api.patch(endpoint, json={"mode": "remote"}, headers=license_account.admin_headers)
    assert mode.status_code == 200
    assert mode.json()["mode"] == "remote"
    uploaded = await api.post(
        f"{ADMIN}/projects/{license_account.project_id}/files",
        headers=license_account.admin_headers,
        json={"files": [{
            "relative_path": "foo__init__.py",
            "content": "__exported__ = ('answer',)\n\nasync def answer():\n    return 42\n",
        }]},
    )
    assert uploaded.status_code == 200

    executed = await api.post(
        f"{PROJECT}/execute", json={**license_account.payload, "entrypoint": "foo__init__.answer"},
    )
    assert executed.status_code == 200
    assert executed.json() == {"ok": True, "result": 42}
    assert (await api.post(f"{PROJECT}/fetch", json=license_account.payload)).status_code == 403

    await update_license(license_account.license_id, status="unlocked")
    for path in ("files", "download"):
        response = await api.get(
            f"{PORTAL}/licenses/{license_account.license_id}/{path}", headers=license_account.portal_headers,
        )
        assert response.status_code == 403


@pytest.mark.anyio
@pytest.mark.parametrize("entrypoint", [
    "module._private", "module.mean", "module.unlisted", "module.dynamic", "module..public", "_module.public",
])
async def test_remote_execution_rejects_unauthorized_entrypoints(api, license_account, entrypoint):
    await update_license(license_account.license_id, mode="remote")
    source = (
        "from statistics import mean\n"
        "__exported__ = ('_private', 'mean', 'dynamic', 'public')\n"
        "def _private():\n    return 1\n"
        "def unlisted():\n    return 2\n"
        "def public():\n    return 3\n"
        "def __getattr__(name):\n    raise AssertionError('Dynamic lookup was used')\n"
    )
    uploaded = await api.post(
        f"{ADMIN}/projects/{license_account.project_id}/files",
        headers=license_account.admin_headers,
        json={"files": [{"relative_path": "module.py", "content": source}],
        },
    )
    assert uploaded.status_code == 200
    result = await api.post(f"{PROJECT}/execute", json={**license_account.payload, "entrypoint": entrypoint})
    assert result.status_code == 403
    assert result.json() == {"detail": "Access denied"}


@pytest.mark.anyio
@pytest.mark.parametrize(("peer", "expected"), [
    ("203.0.113.8", "203.0.113.8"), ("10.0.0.2", "198.51.100.5"),
])
async def test_project_and_portal_share_trusted_proxy_rules(license_account, monkeypatch, peer, expected):
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/24")
    headers = {"X-Forwarded-For": "192.0.2.5, 198.51.100.5, 10.0.0.1"}
    async with AsyncClient(
        transport=ASGITransport(app=app, client=(peer, 12345)), base_url="https://testserver",
    ) as client:
        checked = await client.post(f"{PROJECT}/validate", json=license_account.payload, headers=headers)
        assert checked.status_code == 200
        portal = await client.post(
            f"{PORTAL}/login", json={"license_key": license_account.payload["license_key"]}, headers=headers,
        )
        assert portal.status_code == 200

    async with async_session_factory() as session:
        logs = (await session.scalars(
            select(LicAccessLog).where(LicAccessLog.license_id == license_account.license_id).order_by(LicAccessLog.id)
        )).all()
    assert [(log.mode, log.ip_address) for log in logs] == [(None, expected), ("portal", expected)]


@pytest.mark.anyio
@pytest.mark.parametrize("bad_path", ["../../evil.py", "/root.py", "C:/file.py", "pkg\\file.py"])
async def test_admin_upload_rejects_unsafe_paths(api, license_account, bad_path):
    response = await api.post(
        f"{ADMIN}/projects/{license_account.project_id}/files",
        headers=license_account.admin_headers,
        json={"files": [{"relative_path": bad_path, "content": "pass\n"}]},
    )
    assert response.status_code == 422


@pytest.mark.anyio
async def test_portal_refuses_unsafe_legacy_path_before_building_zip(api, license_account):
    await update_license(license_account.license_id, status="unlocked")
    async with async_session_factory() as session:
        session.add(
            LicProjectFile(
                project_id=license_account.project_id, relative_path="../../evil.py",
                content_enc=crypto.encrypt_at_rest("pass\n"), checksum=crypto.checksum("pass\n"),
            )
        )
        await session.commit()

    response = await api.get(
        f"{PORTAL}/licenses/{license_account.license_id}/download", headers=license_account.portal_headers,
    )
    assert response.status_code == 409
    assert response.headers["Content-Type"] == "application/json"


@pytest.mark.anyio
async def test_upload_and_portal_zip_use_the_same_canonical_paths(api, license_account):
    await update_license(license_account.license_id, status="unlocked")
    source = "answer = 42\n"
    uploaded = await api.post(
        f"{ADMIN}/projects/{license_account.project_id}/files",
        headers=license_account.admin_headers,
        json={"files": [{"relative_path": "pkg//./module.py", "content": source}]},
    )
    assert uploaded.status_code == 200
    assert uploaded.json()[0]["relative_path"] == "pkg/module.py"
    assert (await api.post(f"{PROJECT}/fetch", json=license_account.payload)).status_code == 200
    response = await api.get(
        f"{PORTAL}/licenses/{license_account.license_id}/download", headers=license_account.portal_headers,
    )
    assert response.status_code == 200
    with ZipFile(BytesIO(response.content)) as archive:
        assert archive.namelist() == ["pkg/module.py"]
        assert archive.read("pkg/module.py").decode() == source


@pytest.mark.anyio
@pytest.mark.parametrize(("resolution", "initial_status", "expired", "expected_status", "expected_license"), [
    ("dismiss", "revoked", False, 200, "revoked"),
    ("dismiss", "suspended", False, 200, "suspended"),
    ("reactivate", "suspended", False, 200, "active"),
    ("reactivate", "suspended", True, 409, "suspended"),
    ("reactivate", "revoked", False, 409, "revoked"),
    ("reactivate", "expired", False, 409, "expired"),
    ("reactivate", "unlocked", False, 409, "unlocked"),
    ("unexpected", "suspended", False, 422, "suspended"),
])
async def test_security_event_resolution_checks_license_state(
    api, license_account, monkeypatch, resolution, initial_status, expired, expected_status, expected_license,
):
    reset = AsyncMock()
    monkeypatch.setattr(admin_routes.monitor, "reset", reset)
    expiry = utc_now() + timedelta(days=-1 if expired else 1)
    await update_license(license_account.license_id, status=initial_status, expires_at=expiry, note="original note")
    async with async_session_factory() as session:
        flag = LicSecurityFlag(license_id=license_account.license_id, flag_type="repeated_failures")
        session.add(flag)
        await session.commit()
        flag_id = flag.id

    events = await api.get(f"{ADMIN}/security-events", headers=license_account.admin_headers)
    entry = next(item for item in events.json() if item["id"] == flag_id)
    assert entry["can_reactivate"] is (initial_status == "suspended" and not expired)

    result = await api.patch(
        f"{ADMIN}/security-events/{flag_id}", json={"resolution": resolution}, headers=license_account.admin_headers,
    )
    assert result.status_code == expected_status
    async with async_session_factory() as session:
        lic = await session.get(LicLicense, license_account.license_id)
        flag = await session.get(LicSecurityFlag, flag_id)
        assert lic.status == expected_license
        assert flag.resolved is (expected_status == 200)
        if expected_status == 200 and resolution == "reactivate":
            reset.assert_awaited_once_with(lic.key_hash)
        else:
            assert lic.note == "original note"
            reset.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("second_path", ["pkg/module.py", "pkg//./module.py"])
async def test_admin_upload_refuses_duplicate_normalized_paths(api, license_account, second_path):
    result = await api.post(
        f"{ADMIN}/projects/{license_account.project_id}/files",
        headers=license_account.admin_headers,
        json={"files": [
            {"relative_path": "pkg/module.py", "content": "value = 1\n"},
            {"relative_path": second_path, "content": "value = 2\n"},
        ]},
    )
    assert result.status_code == 400
    async with async_session_factory() as session:
        assert await service.get_all_project_files(session, license_account.project_id) == []


@pytest.mark.anyio
async def test_license_expiry_offset_is_preserved_in_utc(api, license_account):
    result = await api.patch(
        f"{ADMIN}/licenses/{license_account.license_id}/extend",
        headers=license_account.admin_headers,
        json={"expires_at": "2027-01-01T03:00:00+03:00"},
    )
    assert result.status_code == 200
    assert result.json()["expires_at"] == "2027-01-01T00:00:00"
    async with async_session_factory() as session:
        license_row = await session.get(LicLicense, license_account.license_id)
        assert license_row.expires_at == datetime(2027, 1, 1, tzinfo=UTC)
        assert license_row.expires_at.tzinfo == UTC


@pytest.mark.anyio
async def test_payment_claim_records_an_aware_utc_time(api, license_account, monkeypatch):
    now = datetime(2027, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(portal_routes, "utc_now", lambda: now)
    monkeypatch.setattr(portal_routes.security, "send_alert", AsyncMock())
    await update_license(license_account.license_id, price_amount=100, payment_status="unpaid")
    result = await api.post(
        f"{PORTAL}/licenses/{license_account.license_id}/claim-payment",
        json={}, headers=license_account.portal_headers,
    )
    assert result.status_code == 200
    assert result.json()["payment_status"] == "pending"
    assert result.json()["payment_claimed_at"] == "2027-01-01T00:00:00"
    async with async_session_factory() as session:
        license_row = await session.get(LicLicense, license_account.license_id)
        assert license_row.payment_claimed_at == now
        assert license_row.payment_claimed_at.tzinfo == UTC


async def read_with_query_count(api, path, headers):
    statements = 0

    def count_selects(_conn, _cursor, statement, _parameters, _context, _executemany):
        nonlocal statements
        if statement.lstrip().upper().startswith("SELECT"):
            statements += 1

    event.listen(engine.sync_engine, "before_cursor_execute", count_selects)
    try:
        response = await api.get(path, headers=headers)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", count_selects)
    assert response.status_code == 200
    return response.json(), statements


@pytest.mark.anyio
async def test_admin_and_portal_queries_do_not_scale_with_row_count(api, license_account):
    _, initial_clients = await read_with_query_count(api, f"{ADMIN}/clients", license_account.admin_headers)
    _, initial_dashboard = await read_with_query_count(api, f"{ADMIN}/dashboard", license_account.admin_headers)
    _, initial_portal = await read_with_query_count(api, f"{PORTAL}/me", license_account.portal_headers)
    async with async_session_factory() as session:
        empty_client = LicClient(name="Without licenses")
        empty_project = LicProject(name="Without licenses", slug=f"empty-{uuid.uuid4()}")
        second_project = LicProject(name="Second licensed project", slug=f"second-{uuid.uuid4()}")
        files = [
            LicProjectFile(
                project_id=license_account.project_id,
                relative_path=f"module{i}.py", content_enc="unused", checksum="unused", is_enabled=enabled,
            )
            for i, enabled in enumerate((True, True, False))
        ]
        session.add_all([empty_client, empty_project, second_project, *files])
        await session.flush()
        session.add_all([
            LicModuleOverride(license_id=license_account.license_id, project_file_id=files[1].id, is_enabled=False),
            LicModuleOverride(license_id=license_account.license_id, project_file_id=files[2].id, is_enabled=True),
            LicLicense(
                client_id=license_account.client_id, project_id=second_project.id,
                key_hash=uuid.uuid4().hex, key_last4="TEST", mode="local",
            ),
            *(
                LicLicense(
                    client_id=license_account.client_id, project_id=license_account.project_id,
                    key_hash=uuid.uuid4().hex, key_last4="TEST", mode="local", status=state,
                )
                for state in ("active", "suspended", "revoked", "unlocked")
            ),
        ])
        await session.commit()

    clients, client_queries = await read_with_query_count(api, f"{ADMIN}/clients", license_account.admin_headers)
    dashboard, dashboard_queries = await read_with_query_count(api, f"{ADMIN}/dashboard", license_account.admin_headers)
    portal, portal_queries = await read_with_query_count(api, f"{PORTAL}/me", license_account.portal_headers)
    assert initial_clients == client_queries == 2
    assert initial_dashboard == dashboard_queries == 6
    assert initial_portal == portal_queries == 2

    counts = {client["id"]: client["license_count"] for client in clients}
    assert counts[license_account.client_id] == 6
    assert counts[empty_client.id] == 0
    projects = {project["project_id"]: project for project in dashboard["projects"]}
    statuses = ("active", "suspended", "revoked", "unlocked")
    assert [projects[license_account.project_id][state] for state in statuses] == [2, 1, 1, 1]
    assert [projects[empty_project.id][state] for state in statuses] == [0, 0, 0, 0]
    assert len(portal["licenses"]) == 6
    second_permit = next(license_row for license_row in portal["licenses"] if license_row["project_slug"] == second_project.slug)
    assert second_permit["module_count"] == 0
    modules = {
        license_row["id"]: license_row["module_count"]
        for license_row in portal["licenses"] if license_row["id"] != second_permit["id"]
    }
    assert modules.pop(license_account.license_id) == 1
    assert set(modules.values()) == {2}
