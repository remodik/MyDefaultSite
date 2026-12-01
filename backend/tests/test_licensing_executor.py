import asyncio
import json
import os
import signal
import sys
import time
from functools import partial
from pathlib import Path
from textwrap import dedent

import pytest
from licensing.executor import (
    ExecutionError,
    ExecutionTimeout,
    default_executor,
    invoke_project,
)
from licensing.models import LicProjectFile
from licensing.runtime import EntrypointError, ProjectRuntime
from licensing.service import module_path_map
from licensing.virtual_package import VirtualPackage, natural_module_name


def project_call(source):
    return partial(
        invoke_project, {"project_entry.py": "__exported__ = ('run',)\n" + dedent(source)}, "project_entry", "run", {}
    )


def test_executor_runs_in_a_separate_process_and_working_directory():
    result = default_executor().run(project_call("""
        import os
        import tempfile

        def run():
            print('project output')
            return {
                'value': 42,
                'pid': os.getpid(),
                'cwd': os.getcwd(),
                'tmpdir': tempfile.gettempdir(),
            }
    """), timeout=3).value

    assert result["value"] == 42
    assert result["pid"] != os.getpid()
    assert Path(result["cwd"]) != Path.cwd()
    assert Path(result["cwd"]) == Path(result["tmpdir"])
    assert not Path(result["cwd"]).exists()


@pytest.mark.skipif(os.name != "posix", reason="SIGTERM/SIGKILL and waitpid are POSIX-specific")
def test_executor_kills_and_reaps_worker_on_timeout(monkeypatch):
    start = asyncio.create_subprocess_exec
    children = []

    async def record_worker(*args, **kwargs):
        child = await start(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", record_worker)
    project_source = dedent("""
        import signal

        __exported__ = ('run',)

        def run():
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            while True:
                pass
    """)

    runtime = ProjectRuntime()
    module_map = {"project_timeout": "project_timeout.py"}
    cached = runtime.get_or_build(1, 1, "test", {"project_timeout.py": project_source}, module_map)
    finders = list(sys.meta_path)
    with pytest.raises(ExecutionTimeout):
        asyncio.run(runtime.call(cached, "project_timeout.run", {}, module_map, timeout=1.5))

    worker, = children
    assert worker.returncode == -signal.SIGKILL
    with pytest.raises(ChildProcessError):
        os.waitpid(worker.pid, os.WNOHANG)
    assert "project_timeout" not in sys.modules
    assert sys.meta_path == finders


def test_executor_does_not_inherit_server_environment(monkeypatch):
    names = ("SECRET_KEY", "DATABASE_URL", "LICENSING_MASTER_KEY", "RESEND_API_KEY", "PYTHONPATH", "HOME")
    for name in names:
        monkeypatch.setenv(name, "synthetic-server-setting")

    result = default_executor().run(project_call("""
        import os

        def run():
            return {
                name: os.getenv(name)
                for name in ('SECRET_KEY', 'DATABASE_URL', 'LICENSING_MASTER_KEY', 'RESEND_API_KEY', 'PYTHONPATH', 'HOME')
            }
    """), timeout=3)

    assert result.value == dict.fromkeys(names)
    assert os.environ["SECRET_KEY"] == "synthetic-server-setting"


@pytest.mark.skipif(sys.platform != "linux", reason="resource limits are applied only on Linux")
def test_executor_applies_linux_resource_limits():
    result = default_executor().run(project_call("""
        import resource

        def run():
            return {
                name: resource.getrlimit(getattr(resource, 'RLIMIT_' + name))
                for name in ('CPU', 'AS', 'FSIZE', 'NOFILE', 'CORE')
            }
    """), timeout=3).value

    for name, maximum in {"CPU": 4, "AS": 256 * 1024**2, "FSIZE": 16 * 1024**2, "NOFILE": 64}.items():
        soft, hard = result[name]
        assert 0 < soft <= hard <= maximum
    assert result["CORE"] == [0, 0]


@pytest.mark.skipif(sys.platform != "linux", reason="inspects Linux process state")
@pytest.mark.parametrize("wait_for_deadline", [False, True])
def test_executor_stops_subprocesses_in_worker_group(tmp_path, wait_for_deadline):
    child_pid_file = tmp_path / "child.pid"
    call = partial(invoke_project, {"project_entry.py": dedent("""
        import subprocess
        import sys
        import time
        from pathlib import Path

        __exported__ = ("run",)

        def run(pid_file, wait_for_deadline):
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
            Path(pid_file).write_text(str(child.pid))
            if wait_for_deadline:
                time.sleep(120)
            return True
    """)}, "project_entry", "run", {"pid_file": str(child_pid_file), "wait_for_deadline": wait_for_deadline})
    if wait_for_deadline:
        with pytest.raises(ExecutionTimeout):
            default_executor().run(call, timeout=1.5)
    else:
        assert default_executor().run(call, timeout=3).value is True

    proc = Path("/proc") / child_pid_file.read_text() / "stat"
    for _ in range(100):
        try:
            data = proc.read_text()
        except FileNotFoundError:
            break
        if data.rsplit(") ", 1)[1][0] == "Z":
            break
        time.sleep(0.01)
    else:
        pytest.fail("worker subprocess is still running")


def test_runtime_supports_async_entrypoints_and_project_imports():
    runtime = ProjectRuntime()
    sources = {
        "project_lib/entry.py": (
            "from .helper import increment\n"
            "__exported__ = ('run',)\n"
            "async def run(value):\n    return increment(value)\n"
        ),
        "project_lib/helper.py": "def increment(value):\n    return value + 1\n",
    }
    module_map = {"project_lib.entry": "project_lib/entry.py", "project_lib.helper": "project_lib/helper.py"}
    cached = runtime.get_or_build(1, 1, "test", sources, module_map)

    assert asyncio.run(runtime.call(cached, "project_lib.entry.run", {"value": 41}, module_map)) == 42
    with pytest.raises(EntrypointError, match="Unknown entrypoint: project_lib.entry.missing"):
        asyncio.run(runtime.call(cached, "project_lib.entry.missing", {}, module_map))
    assert "project_lib.entry" not in sys.modules


@pytest.mark.parametrize(("path", "dotted", "package"), [
    ("__init__.py", "", True),
    ("pkg/__init__.py", "pkg", True),
    ("foo__init__.py", "foo__init__", False),
    ("pkg/foo__init__.py", "pkg.foo__init__", False),
])
def test_module_names_keep_init_suffixes_in_ordinary_modules(path, dotted, package):
    assert natural_module_name(path) == (dotted, package)
    expected = {dotted: path} if dotted else {}
    assert module_path_map([LicProjectFile(relative_path=path)]) == expected


def test_virtual_package_preserves_a_standard_library_module_with_a_matching_project_name():
    with VirtualPackage({"json.py": ""}) as package:
        assert package.import_module("json") is json
        assert not package.owns_module("json", json)
    assert sys.modules["json"] is json


def test_workers_use_standard_library_priority_and_fresh_project_modules():
    async def concurrent_calls():
        runtime = ProjectRuntime()
        sources = {
            "worker_state.py": (
                "import statistics\n"
                "__exported__ = ('run',)\n"
                "count = 0\n"
                "async def run():\n"
                "    global count\n"
                "    count += 1\n"
                "    return [count, statistics.mean([1, 3])]\n"
            ),
            "statistics.py": "raise AssertionError('Project replaced the standard library')\n",
        }
        module_map = {"worker_state": "worker_state.py", "statistics": "statistics.py"}
        cached = runtime.get_or_build(1, 1, "test", sources, module_map)
        return await asyncio.gather(
            runtime.call(cached, "worker_state.run", {}, module_map),
            runtime.call(cached, "worker_state.run", {}, module_map),
        )

    assert asyncio.run(concurrent_calls()) == [[1, 2], [1, 2]]
    assert "worker_state" not in sys.modules


@pytest.mark.skipif(os.name != "posix", reason="waitpid is POSIX-specific")
def test_cancelling_async_execution_reaps_the_worker(monkeypatch):
    start = asyncio.create_subprocess_exec
    children = []

    async def start_and_cancel():
        started = asyncio.Event()

        async def record_worker(*args, **kwargs):
            child = await start(*args, **kwargs)
            children.append(child)
            started.set()
            return child

        monkeypatch.setattr(asyncio, "create_subprocess_exec", record_worker)
        task = asyncio.create_task(default_executor().run_async(
            project_call("def run():\n    while True:\n        pass\n"), timeout=5,
        ))
        await asyncio.wait_for(started.wait(), timeout=3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(start_and_cancel())
    worker, = children
    assert worker.returncode is not None
    with pytest.raises(ChildProcessError):
        os.waitpid(worker.pid, os.WNOHANG)


def test_worker_system_exit_is_reported_as_process_exit():
    with pytest.raises(ExecutionError, match="Worker exited with status 7"):
        default_executor().run(project_call("def run():\n    raise SystemExit(7)\n"), timeout=3)
