import asyncio
import importlib
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from licensed_loader.builder import build
from licensed_loader.loader import LoadedPackage


def build_source(**options):
    kwargs = {
        "license_key": "LL_synthetic",
        "server_url": "https://example.test",
        "project_slug": "test-project",
        **options,
    }
    return build(**kwargs)


def test_unload_removes_only_the_origin_of_this_package():
    protected = {name: importlib.import_module(name) for name in ("os", "sys", "httpx", "licensed_loader")}
    first = LoadedPackage({
        "loader_first.py": "value = 1",
        "loader_shared/__init__.py": "",
        "loader_shared/first.py": "value = 1",
        **{f"{name}.py": "value = 0" for name in protected},
    })
    second = LoadedPackage({
        "loader_second.py": "value = 2",
        "loader_shared/__init__.py": "",
        "loader_shared/second.py": "value = 2",
    })
    try:
        assert sys.meta_path[-2:] == [first._finder, second._finder]
        assert first.loader_first.value == 1
        assert first.import_module("loader_shared.first").value == 1
        remaining = second.loader_second
        assert remaining.__spec__.origin == f"<licensed:{second._instance_id}:loader_second>"
        assert first._instance_id != second._instance_id
        with pytest.raises(ModuleNotFoundError):
            second.import_module("loader_shared.second")
        for name in protected:
            assert first._finder.find_spec(name) is None

        first.unload()
        assert sys.modules["loader_second"] is remaining
        assert "loader_first" not in sys.modules
        assert "loader_shared.first" not in sys.modules
        assert first._modules == {}
        assert first.top_level == set()
        assert second.import_module("loader_shared.second").value == 2
        for name, module in protected.items():
            assert sys.modules[name] is module
    finally:
        first.unload()
        second.unload()


def test_loader_does_not_mount_children_of_host_packages(monkeypatch, tmp_path):
    host_root = tmp_path / "loader_host_package"
    host_root.mkdir()
    (host_root / "__init__.py").write_text("value = 'host'", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    project = LoadedPackage({
        "loader_host_package/__init__.py": "value = 'project'",
        "loader_host_package/extra.py": "value = 'project child'",
    })
    try:
        with pytest.raises(ModuleNotFoundError):
            project.import_module("loader_host_package")
        assert "loader_host_package" not in sys.modules
        host = importlib.import_module("loader_host_package")
        assert host.value == "host"
        with pytest.raises(ModuleNotFoundError):
            importlib.import_module("loader_host_package.extra")
        project.unload()
        assert sys.modules["loader_host_package"] is host
    finally:
        project.unload()
        sys.modules.pop("loader_host_package", None)


def test_loader_mounts_python_files_with_exact_package_names():
    project = LoadedPackage({
        "__init__.py": "",
        "foo__init__.py": "value = 'file'",
        "loader_regular/__init__.py": "value = 'package'",
        "loader_regular/child.py": "from . import value",
        "loader_regular/settings.json": "must not run",
        "notes.txt": "must not run",
    })
    try:
        assert project.top_level == {"foo__init__", "loader_regular"}
        assert project.foo__init__.value == "file"
        assert project.import_module("loader_regular.child").value == "package"
        with pytest.raises(ModuleNotFoundError):
            project.import_module("loader_regular.settings")
    finally:
        project.unload()


def test_builder_validates_inputs_and_uses_string_literals():
    with pytest.raises(ValueError, match="project_slug"):
        build_source(project_slug='test"""\nimport os')
    with pytest.raises(ValueError, match="server_url"):
        build_source(server_url="file:///tmp/server")
    with pytest.raises(ValueError, match="server_url"):
        build_source(server_url='https://example.test/"""\nnext')
    with pytest.raises(ValueError, match="mode"):
        build_source(mode='local"')

    source = build_source(project_slug='test"""', kind="extension", embed=False)
    scope = {"__name__": "test_extension"}
    exec(compile(source, "<generated-extension>", "exec"), scope)
    assert scope["PROJECT_SLUG"] == 'test"""'
    assert scope["SERVER_URL"] == "https://example.test"
    assert scope["MODE"] == "local"


def test_embedded_wrapper_uses_its_bundle_even_with_local_runtime(tmp_path):
    (tmp_path / "licensed_loader.py").write_text(
        'raise AssertionError("local licensed_loader was imported")', encoding="utf-8",
    )
    (tmp_path / "generated.py").write_text(build_source(), encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-c", """
import runpy
import sys
from types import ModuleType

finders = list(sys.meta_path)
first = runpy.run_path("generated.py")["project"]
assert "licensed_loader" not in sys.modules
assert type(first).__module__.startswith("_licensed_loader_")
assert sys.meta_path == finders

host_runtime = ModuleType("licensed_loader")
sys.modules["licensed_loader"] = host_runtime
second = runpy.run_path("generated.py")["project"]
assert type(first) is type(second)
assert sys.modules["licensed_loader"] is host_runtime
assert sys.meta_path == finders
"""],
        cwd=tmp_path, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr


def extension_scope(**options):
    source = build_source(kind="extension", embed=False, guard=False, **options)
    scope = {"__name__": "test_extension"}
    exec(compile(source, "<generated-extension>", "exec"), scope)
    return scope


def test_extension_logs_failed_import_and_cleans_up_after_teardown_exception(caplog):
    scope = extension_scope()
    pkg = LoadedPackage({
        "loader_bad_hook.py": "raise RuntimeError('import failed')",
        "loader_ok_hook.py": """
def setup(bot):
    bot.registered = True

async def teardown(bot):
    raise RuntimeError("user teardown failed")
""",
    })
    project = SimpleNamespace(
        load=AsyncMock(return_value=pkg), aclose=AsyncMock(side_effect=pkg.unload),
        start_revalidation=Mock(),
    )
    scope["project"] = project
    bot = Mock()

    async def scenario():
        await scope["setup"](bot)
        assert bot.registered is True
        assert "loader_bad_hook" in caplog.text
        bot.add_listener.assert_called_once_with(scope["_on_ready_revalidate"], "on_ready")
        await scope["_on_ready_revalidate"]()
        await scope["_on_ready_revalidate"]()
        project.start_revalidation.assert_called_once()

        with pytest.raises(RuntimeError, match="user teardown failed"):
            await scope["teardown"](bot)
        assert scope["_pkg"] is None
        project.aclose.assert_awaited_once()
        bot.remove_listener.assert_called_once_with(scope["_on_ready_revalidate"], "on_ready")
        await scope["_on_ready_revalidate"]()
        project.start_revalidation.assert_called_once()

    try:
        asyncio.run(scenario())
    finally:
        pkg.unload()


def test_explicit_extension_hook_must_be_callable():
    scope = extension_scope(entry="loader_invalid_hook")
    pkg = LoadedPackage({"loader_invalid_hook.py": "setup = 3\nteardown = 4"})
    scope["project"] = SimpleNamespace(load=AsyncMock(return_value=pkg), aclose=AsyncMock(side_effect=pkg.unload))
    bot = Mock()

    async def scenario():
        assert scope["_resolve_teardown"](pkg) is None
        with pytest.raises(RuntimeError, match="не найден setup"):
            await scope["setup"](bot)
        assert scope["_pkg"] is None
        scope["project"].aclose.assert_awaited_once()
        bot.add_listener.assert_not_called()

    try:
        asyncio.run(scenario())
    finally:
        pkg.unload()
