from datetime import datetime, timedelta
from io import BytesIO

import pytest
import server
from auth import routers as auth_routes
from automute import routers
from automute.models import AutoMuteLog
from core.config import AVATAR_IMAGE_SIZE
from core.limiter import client_ip
from core.security import create_access_token
from core.time import utc_now
from database import Base, User, get_session
from fastapi import Request
from httpx import ASGITransport, AsyncClient
from license.models import License
from license.utils import hmac_sha256_hex, sign_response, signed_response
from PIL import Image
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

pytestmark = pytest.mark.anyio
HWID = "synthetic-hwid"
SCREENSHOT_PATH = "/api/automute/log/1/screenshot"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def upload_api(monkeypatch, tmp_path):
    monkeypatch.setenv("LICENSE_SECRET", "synthetic-test-signing-key")
    monkeypatch.delenv("AUTOMUTE_ALLOW_LEGACY_QUERY_SIGNATURE", raising=False)
    monkeypatch.setattr(routers, "SCREENSHOTS_DIR", tmp_path / "private")
    monkeypatch.setattr(routers, "LEGACY_SCREENSHOTS_DIR", tmp_path / "legacy")
    monkeypatch.setattr(auth_routes.storage, "is_configured", lambda: False)

    avatars = tmp_path / "avatars"
    avatars.mkdir()
    monkeypatch.setattr(auth_routes, "AVATARS_DIR", avatars)
    mount = next(route for route in server.app.routes if route.path == "/uploads/avatars")
    monkeypatch.setattr(mount.app, "directory", str(avatars))
    monkeypatch.setattr(mount.app, "all_directories", [str(avatars)])

    engine = create_async_engine("sqlite+aiosqlite://")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def session_override():
        async with sessions() as session:
            yield session

    monkeypatch.setitem(server.app.dependency_overrides, get_session, session_override)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            session.add_all([
                User(id="owner", username="owner"),
                User(id="other", username="other"),
                User(id="admin", username="admin", role="admin"),
            ])
            session.add_all([
                AutoMuteLog(id=log_id, user_id=owner, hwid=HWID, player_name="player",
                            category_name="category", triggered_at=datetime(2026, 1, 1))
                for log_id, owner in [(1, "owner"), (2, "owner"), (3, "other")]
            ])
            await session.commit()

        async with AsyncClient(transport=ASGITransport(app=server.app), base_url="http://testserver") as client:
            yield client, sessions
    finally:
        await engine.dispose()


def bearer(user_id):
    return {"Authorization": f"Bearer {create_access_token({'sub': user_id})}"}


def jpeg():
    with BytesIO() as data:
        Image.new("RGB", (6, 4), "navy").save(data, "JPEG")
        return data.getvalue()


def screenshot_signature():
    return hmac_sha256_hex(f"{HWID}|1")


async def test_mod_log_verifies_versioned_wire_payload_and_signs_response(upload_api):
    client, sessions = upload_api
    async with sessions() as session:
        session.add(License(
            key="MODS-TEST-0001", used=True, hwid=HWID, user_id="owner",
            expires_at=utc_now() + timedelta(days=1),
        ))
        await session.commit()

    payload = signed_response({
        "hwid": HWID, "player_name": "Игрок", "category_name": "Категория", "word": None,
    })
    path = "/api/automute/log"
    legacy = {key: value for key, value in payload.items() if key != "signature_version"}
    assert (await client.post(path, json=legacy)).status_code == 422

    tampered = await client.post(path, json={**payload, "player_name": "Другой игрок"})
    assert tampered.status_code == 200
    rejected = tampered.json()
    assert rejected["success"] is False
    assert rejected["sign"] == sign_response(rejected)

    response = await client.post(path, json=payload)
    assert response.status_code == 200
    accepted = response.json()
    assert accepted["success"] is True
    assert accepted["signature_version"] == 2
    assert accepted["sign"] == sign_response(accepted)


async def test_screenshot_is_reencoded_and_requires_owner_or_admin(upload_api):
    client, _ = upload_api
    original = jpeg()
    response = await client.post(
        SCREENSHOT_PATH, params={"hwid": HWID}, headers={"X-Automute-Signature": screenshot_signature()},
        files={"file": ("upload.dat", original, "application/octet-stream")},
    )
    assert response.status_code == 200
    assert response.json()["url"] == SCREENSHOT_PATH
    stored = (routers.SCREENSHOTS_DIR / "1.png").read_bytes()
    with Image.open(BytesIO(stored)) as image:
        assert image.format == "PNG"
        assert image.size == (6, 4)

    assert (await client.get("/uploads/automute_screenshots/1.png")).status_code == 404
    assert (await client.get(SCREENSHOT_PATH)).status_code == 401
    assert (await client.get(SCREENSHOT_PATH, headers=bearer("other"))).status_code == 404
    for user in ("owner", "admin"):
        fetched = await client.get(SCREENSHOT_PATH, headers=bearer(user))
        assert fetched.status_code == 200
        assert fetched.content == stored
        assert fetched.headers["content-type"] == "image/png"
        assert "no-store" in fetched.headers["cache-control"]

    private = routers.SCREENSHOTS_DIR / "1.png"
    other_file = private.with_name("unrelated.png")
    other_file.write_bytes(stored)
    private.unlink()
    private.symlink_to(other_file)
    assert (await client.get(SCREENSHOT_PATH, headers=bearer("owner"))).status_code == 404


async def test_legacy_screenshot_is_private_and_traversal_is_rejected(upload_api, tmp_path):
    client, sessions = upload_api
    filename = "1_a1b2c3d4.png"
    root = routers.LEGACY_SCREENSHOTS_DIR
    root.mkdir()
    (root / filename).write_bytes(jpeg())
    outside = tmp_path / filename
    outside.write_bytes(jpeg())
    (root / "symlink").symlink_to(tmp_path, target_is_directory=True)

    async def set_screenshot(relative):
        async with sessions() as session:
            log = await session.get(AutoMuteLog, 1)
            log.screenshot_url = f"/uploads/automute_screenshots/{relative}"
            await session.commit()

    await set_screenshot(filename)
    assert (await client.get(f"/uploads/automute_screenshots/{filename}")).status_code == 404
    response = await client.get(SCREENSHOT_PATH, headers=bearer("owner"))
    assert response.status_code == 200
    with Image.open(BytesIO(response.content)) as image:
        assert image.format == "PNG"

    (root / "owner").mkdir()
    (root / "owner" / filename).write_bytes(jpeg())
    await set_screenshot(f"owner/{filename}")
    assert (await client.get(SCREENSHOT_PATH, headers=bearer("owner"))).status_code == 200

    sibling = root.with_name("legacy-other")
    sibling.mkdir()
    (sibling / filename).write_bytes(jpeg())
    for relative in (f"../{filename}", f"../legacy-other/{filename}", f"symlink/{filename}"):
        await set_screenshot(relative)
        assert (await client.get(SCREENSHOT_PATH, headers=bearer("owner"))).status_code == 404


@pytest.mark.parametrize("route", ["avatar", "screenshot"])
async def test_oversized_upload_stops_reading_request_stream(upload_api, route):
    client, _ = upload_api
    if route == "avatar":
        path, limit, params = "/api/me/avatar", auth_routes.MAX_AVATAR_FILE_SIZE_BYTES, {}
        headers = bearer("owner")
    else:
        path, limit, params = SCREENSHOT_PATH, routers.MAX_SCREENSHOT_BYTES, {"hwid": HWID}
        headers = {"X-Automute-Signature": screenshot_signature()}
    headers["Content-Type"] = "multipart/form-data; boundary=example"

    async def stream():
        yield b'--example\r\nContent-Disposition: form-data; name="file"; filename="image.png"\r\n\r\n'
        for offset in range(0, limit, 65536):
            yield b"x" * min(65536, limit - offset)
        yield b"x"
        pytest.fail("Server kept reading after the upload exceeded the byte limit")

    response = await client.post(path, params=params, headers=headers, content=stream())
    assert response.status_code == 413
    assert not routers.SCREENSHOTS_DIR.exists()
    assert not list(auth_routes.AVATARS_DIR.iterdir())


async def test_image_validation_uses_content_not_the_mime_header(upload_api):
    client, _ = upload_api
    bad = {"file": ("fake.png", b"not an image", "image/png")}
    screenshot = await client.post(SCREENSHOT_PATH, params={"hwid": HWID}, files=bad,
                                   headers={"X-Automute-Signature": screenshot_signature()})
    assert screenshot.status_code == 400
    assert not routers.SCREENSHOTS_DIR.exists()

    auth = bearer("owner")
    assert (await client.post("/api/me/avatar", headers=auth, files=bad)).status_code == 400
    avatar = await client.post("/api/me/avatar", headers=auth,
                               files={"file": ("avatar.dat", jpeg(), "text/plain")})
    assert avatar.status_code == 200
    public = await client.get(avatar.json()["avatar_url"])
    assert public.status_code == 200
    with Image.open(BytesIO(public.content)) as image:
        assert image.format == "JPEG"
        assert image.size == AVATAR_IMAGE_SIZE


async def test_legacy_query_signature_requires_opt_in(upload_api, monkeypatch, caplog):
    client, _ = upload_api
    params = {"hwid": HWID, "sign": screenshot_signature()}
    files = {"file": ("screenshot.jpg", jpeg(), "image/jpeg")}
    assert (await client.post(SCREENSHOT_PATH, params=params, files=files)).status_code == 403
    monkeypatch.setenv("AUTOMUTE_ALLOW_LEGACY_QUERY_SIGNATURE", "true")
    assert (await client.post(SCREENSHOT_PATH, params=params, files=files)).status_code == 200
    assert "deprecated screenshot query signature" in caplog.text
    assert params["sign"] not in caplog.text


async def test_logs_total_counts_all_matching_rows(upload_api):
    client, _ = upload_api
    auth = bearer("owner")
    for offset, expected_ids in [(0, [2]), (1, [1]), (2, [])]:
        response = await client.get("/api/automute/me/logs", params={"limit": 1, "offset": offset}, headers=auth)
        assert response.status_code == 200
        payload = response.json()
        assert payload["total"] == 2
        assert [item["id"] for item in payload["items"]] == expected_ids


@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        (("203.0.113.8", 12345), "192.0.2.7", "203.0.113.8"),
        (("10.0.0.2", 12345), "192.0.2.7, 203.0.113.8, 10.0.0.1", "203.0.113.8"),
        (("10.0.0.2", 12345), "192.0.2.7, invalid, 10.0.0.1", "10.0.0.2"),
        (("10.0.0.2", 0), "192.0.2.7", "unknown"),
    ],
)
def test_automute_trusts_forwarded_headers_only_from_known_peers(monkeypatch, peer, forwarded, expected):
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/24")
    request = Request({"type": "http", "client": peer, "headers": [(b"x-forwarded-for", forwarded.encode())]})
    assert client_ip(request) == expected
