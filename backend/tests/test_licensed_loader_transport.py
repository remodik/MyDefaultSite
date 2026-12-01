import asyncio
import base64
import json
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace

import httpx
import pytest
from licensing.crypto import encrypt_archive

from licensed_loader import (
    DecryptionError,
    LicensedLoaderError,
    LicensedProject,
    ServerUnavailable,
    _http,
    crypto,
)
from licensed_loader import project as project_module
from licensed_loader.builder import build

pytestmark = pytest.mark.anyio
LICENSE_KEY = "LL_synthetic_for_transport_tests"
SERVER_URL = "https://licensing.example.test"
SLUG = "test-project"
MODULE = "loader_transport_module"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def mock_http(monkeypatch):
    def install(handler):
        clients = []

        def new_client(*_args, **_kwargs):
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            clients.append(client)
            return client

        monkeypatch.setattr(_http, "new_client", new_client)
        return clients

    return install


def new_project(**options):
    settings = {
        "license_key": LICENSE_KEY, "server_url": SERVER_URL, "project_slug": SLUG,
        "revalidate_interval": 0, "retries": 0, "hardware_fingerprint": "test-device", **options,
    }
    return LicensedProject(**settings)


def archive(plaintext):
    return {"archive": encrypt_archive(plaintext, LICENSE_KEY, SLUG)}


def valid_archive(value):
    return archive(json.dumps({"files": {f"{MODULE}.py": f"value = {value}"}}).encode())


async def test_first_validation_occurs_below_ttl_even_after_loading(mock_http, monkeypatch):
    monkeypatch.setattr(project_module, "time", SimpleNamespace(monotonic=lambda: 5.0))
    paths = []

    def respond(request):
        paths.append(request.url.path)
        if request.url.path.endswith("/fetch"):
            return httpx.Response(200, json=valid_archive(1))
        return httpx.Response(200, json={"valid": True, "modules": [MODULE]})

    clients = mock_http(respond)
    project = new_project()
    async with project:
        assert project._last_validate is None
        await project.ensure_fresh()
        await project.ensure_fresh()
        assert project.module_allowed(MODULE)
    assert paths == ["/api/v1/project/fetch", "/api/v1/project/validate"]
    assert len(clients) == 1 and clients[0].is_closed


@pytest.mark.parametrize("response_status", [200, 503])
async def test_concurrent_revalidation_makes_one_request_after_ttl(mock_http, monkeypatch, response_status):
    clock = SimpleNamespace(now=5.0)
    monkeypatch.setattr(project_module, "time", SimpleNamespace(monotonic=lambda: clock.now))
    requests = 0
    requested = asyncio.Event()
    complete = asyncio.Event()

    async def respond(_request):
        nonlocal requests
        requests += 1
        if requests == 1:
            return httpx.Response(200, json={"valid": True, "modules": [MODULE]})
        requested.set()
        await complete.wait()
        return httpx.Response(response_status, json={"valid": True, "modules": [MODULE]})

    mock_http(respond)
    project = new_project()
    try:
        await project.ensure_fresh()
        clock.now = 65.0
        tasks = [asyncio.create_task(project.ensure_fresh()) for _ in range(10)]
        await requested.wait()
        await asyncio.sleep(0)
        complete.set()
        await asyncio.gather(*tasks)
        assert requests == 2
    finally:
        complete.set()
        await project.aclose()


@pytest.mark.parametrize("body", [
    b'{"valid":true}',
    b'{"valid":true,"modules":null}',
    b'{"valid":true,"modules":["loader_transport_module",42]}',
    b'{"valid":true,"modules":["loader_transport_module",""]}',
    b"[]",
    b"invalid json",
])
async def test_malformed_validation_fails_closed(mock_http, body):
    def respond(request):
        if request.url.path.endswith("/fetch"):
            return httpx.Response(200, json=valid_archive(1))
        return httpx.Response(200, content=body)

    mock_http(respond)
    async with new_project() as project:
        assert project.module_allowed(MODULE)
        assert await project.revalidate_now() is False
        assert not project.module_allowed(MODULE)
        assert project.module_allowed("host_bot")


async def test_remote_mode_does_not_fetch_archive(mock_http):
    def forbidden(_request):
        pytest.fail("Remote mode must not request source code")

    mock_http(forbidden)
    async with new_project(mode="remote") as project:
        with pytest.raises(LicensedLoaderError, match="only available in local mode"):
            await project.load()


@pytest.mark.parametrize("reply", [
    {},
    {"archive": None},
    archive(b"invalid JSON"),
    archive(b"\xff"),
    archive(b'{"other":{}}'),
    archive(b'{"files":[]}'),
    archive(b'{"files":{"core.py":4}}'),
])
async def test_bad_fetch_keeps_previous_package(mock_http, reply):
    responses = iter((valid_archive(1), reply))
    mock_http(lambda _request: httpx.Response(200, json=next(responses)))
    async with new_project() as project:
        current = project.package
        assert current.import_module(MODULE).value == 1
        with pytest.raises(DecryptionError):
            await project.load()
        assert project.package is current
        assert current.import_module(MODULE).value == 1


async def test_failed_context_entry_closes_transport(mock_http):
    clients = mock_http(lambda _request: httpx.Response(200, json={}))
    with pytest.raises(DecryptionError):
        async with new_project():
            pytest.fail("A context opened with a malformed archive")
    assert len(clients) == 1 and clients[0].is_closed


async def test_install_failure_keeps_previous_package(mock_http, monkeypatch):
    mock_http(lambda _request: httpx.Response(200, json=valid_archive(1)))
    async with new_project() as project:
        current = project.package

        def fail(*_args, **_kwargs):
            raise RuntimeError("installation failed")

        monkeypatch.setattr(project_module, "LoadedPackage", fail)
        with pytest.raises(RuntimeError, match="installation failed"):
            await project.load()
        assert project.package is current
        assert current.import_module(MODULE).value == 1


async def test_successful_reload_switches_package_and_reuses_transport(mock_http):
    responses = iter((1, 2))
    clients = mock_http(lambda _request: httpx.Response(200, json=valid_archive(next(responses))))
    async with new_project() as project:
        original = project.package
        assert original.import_module(MODULE).value == 1
        updated = await project.load()
        assert project.package is updated
        assert updated.import_module(MODULE).value == 2
        with pytest.raises(ModuleNotFoundError):
            original.import_module(MODULE)
    assert len(clients) == 1 and clients[0].is_closed


def test_sync_discord_setup_closes_pool_before_switching_loops(mock_http):
    source = """
import asyncio

async def setup(bot):
    await asyncio.gather(*(bot.project.ensure_fresh() for _ in range(2)))
"""

    async def respond(request):
        if request.url.path.endswith("/fetch"):
            manifest = json.dumps({"files": {f"{MODULE}.py": source}}).encode()
            return httpx.Response(200, json=archive(manifest))
        await asyncio.sleep(0)
        return httpx.Response(200, json={"valid": True, "modules": [MODULE]})

    clients = mock_http(respond)
    wrapper = build(
        license_key=LICENSE_KEY, server_url=SERVER_URL, project_slug=SLUG, kind="extension",
        embed=False, guard=False, revalidate=0,
    )
    scope = {"__name__": "transport_test_extension"}
    exec(compile(wrapper, "<transport-test-extension>", "exec"), scope)
    project = scope["project"]
    bot = SimpleNamespace(project=project, add_listener=lambda *_: None, remove_listener=lambda *_: None)
    scope["setup"](bot)
    assert len(clients) == 1 and clients[0].is_closed
    assert scope["_pkg"] is project.package

    async def ready_and_teardown():
        try:
            await asyncio.gather(*(project.ensure_fresh(0) for _ in range(2)))
            assert len(clients) == 2
            assert not clients[1].is_closed
        finally:
            await scope["teardown"](bot)

    asyncio.run(ready_and_teardown())
    assert all(client.is_closed for client in clients)
    assert scope["_pkg"] is None


@pytest.mark.parametrize(("field", "value", "message"), [
    ("salt", 123, "salt.*Base64 string"),
    ("ciphertext", "é", "Invalid Base64.*ciphertext"),
    ("nonce", "broken!", "Invalid Base64.*nonce"),
    ("nonce", base64.b64encode(b"12345678901").decode(), "nonce.*exactly 12 bytes"),
    ("salt", base64.b64encode(b"short").decode(), "salt.*at least 16 bytes"),
])
async def test_crypto_rejects_bad_envelopes(field, value, message):
    envelope = encrypt_archive(b"test archive", LICENSE_KEY, SLUG)
    assert crypto.decrypt_archive(envelope, LICENSE_KEY, SLUG) == b"test archive"
    envelope[field] = value
    with pytest.raises(DecryptionError, match=message):
        crypto.decrypt_archive(envelope, LICENSE_KEY, SLUG)


@pytest.mark.parametrize(("options", "error"), [
    ({"server_url": "http://example.test"}, "requires HTTPS"),
    ({"server_url": "http://localhost.example.test"}, "requires HTTPS"),
    ({"server_url": "https://user:pass@example.test"}, "no credentials"),
    ({"verify_ssl": False}, "requires allow_insecure=True"),
    ({"retries": -1}, "non-negative"),
])
async def test_transport_configuration_rejects_insecure_defaults(options, error):
    with pytest.raises(ValueError, match=error):
        new_project(**options)


@pytest.mark.parametrize("options", [
    {"server_url": "http://localhost:9000"},
    {"server_url": "http://127.0.0.1:9000"},
    {"server_url": "http://example.test", "allow_insecure": True},
    {"verify_ssl": False, "allow_insecure": True},
])
async def test_transport_configuration_accepts_loopback_and_explicit_opt_in(options, mock_http):
    mock_http(lambda _request: httpx.Response(200, json={"result": "ok"}))
    async with new_project(mode="remote", **options) as project:
        assert await project.call("core.action") == "ok"


@pytest.mark.parametrize("body", [b"broken", b"[]", b"null", b"42"])
async def test_http_success_with_malformed_json_is_server_unavailable(body, mock_http):
    mock_http(lambda _request: httpx.Response(200, content=body))
    async with new_project(mode="remote") as project:
        with pytest.raises(ServerUnavailable, match="JSON"):
            await project.call("core.action")


async def test_http_retry_after_supports_seconds_dates_and_backoff(monkeypatch, mock_http):
    retry_date = datetime.now(timezone.utc) + timedelta(minutes=10)
    retry_after = iter(("3", format_datetime(retry_date, usegmt=True), "invalid", None))
    delays = []

    def respond(_request):
        value = next(retry_after)
        if value is not None:
            return httpx.Response(429, headers={"Retry-After": value})
        return httpx.Response(200, json={"result": "ok"})

    async def record_delay(seconds):
        delays.append(seconds)

    monkeypatch.setattr(_http, "asyncio", SimpleNamespace(sleep=record_delay))
    clients = mock_http(respond)
    async with new_project(mode="remote", retries=3) as project:
        assert await project.call("core.action") == "ok"
        assert len(clients) == 1
    assert delays == [3.0, 30.0, 2.0]
    assert clients[0].is_closed
