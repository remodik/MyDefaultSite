"""Run trusted Mode B project code in a resource-limited worker process."""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import os
import pickle
import signal
import subprocess
import sys
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_MAX_OUTPUT_BYTES = 16 * 1024 * 1024
_TERMINATION_GRACE = 0.2
_WORKER_CODE = """
import sys

sys.path.insert(0, sys.argv[1])
from licensing.executor import _apply_linux_limits, _worker_main

if sys.platform == "linux":
    _apply_linux_limits(int(sys.argv[2]), int(sys.argv[3]) if sys.argv[3] else None)
_worker_main()
"""


class ExecutionTimeout(Exception):
    pass


class ExecutionError(Exception):
    """An execution or worker failure."""

    def __init__(self, message: str, original: BaseException | None = None) -> None:
        super().__init__(message)
        self.original = original


class EntrypointError(Exception):
    """Malformed or unauthorized project entrypoint."""


@dataclass
class ExecutionResult:
    value: Any


class Executor(Protocol):
    def run(self, func: Callable[[], Any], timeout: float) -> ExecutionResult: ...

    async def run_async(self, func: Callable[[], Any], timeout: float) -> ExecutionResult: ...


class ProcessExecutor:
    """Run a picklable callable with a JSON-serialisable result in a fresh process."""

    def __init__(self, memory_mb: int | None = 256) -> None:
        self._memory_mb = memory_mb

    def run(self, func: Callable[[], Any], timeout: float) -> ExecutionResult:
        return asyncio.run(self.run_async(func, timeout))

    async def run_async(self, func: Callable[[], Any], timeout: float) -> ExecutionResult:
        if not math.isfinite(timeout) or timeout <= 0:
            raise ExecutionTimeout("Execution requires a positive finite timeout")
        try:
            request = pickle.dumps(func)
        except (pickle.PicklingError, AttributeError, TypeError) as exc:
            raise ExecutionError("Worker callable is not serialisable", exc) from exc
        return await self._run_worker(request, timeout)

    async def _run_worker(self, request: bytes, timeout: float) -> ExecutionResult:
        with tempfile.TemporaryDirectory(prefix="lic-exec-") as cwd, tempfile.TemporaryFile(dir=cwd) as output:
            env = {"TMPDIR": cwd}
            if os.name == "nt":
                env.update(TEMP=cwd, TMP=cwd)
                if "SYSTEMROOT" in os.environ:
                    env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
            try:
                process = await asyncio.create_subprocess_exec(
                    sys.executable, "-I", "-B", "-c", _WORKER_CODE, str(_BACKEND_DIR),
                    str(math.ceil(timeout) + 1), "" if self._memory_mb is None else str(self._memory_mb),
                    cwd=cwd,
                    env=env,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=output,
                    stderr=asyncio.subprocess.DEVNULL,
                    close_fds=True,
                    start_new_session=os.name == "posix",
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise ExecutionError("Could not start execution worker", exc) from exc

            try:
                await asyncio.wait_for(process.communicate(request), timeout)
            except TimeoutError as exc:
                raise ExecutionTimeout(f"Execution exceeded {timeout:.1f}s") from exc
            finally:
                await _stop_worker(process)

            if process.returncode != 0:
                raise ExecutionError(f"Worker exited with status {process.returncode}")

            output.seek(0)
            response = output.read(_MAX_OUTPUT_BYTES + 1)

        if len(response) > _MAX_OUTPUT_BYTES:
            raise ExecutionError("Worker result exceeded the output limit")
        try:
            kind, value = json.loads(response)
        except (ValueError, TypeError, RecursionError) as exc:
            raise ExecutionError("Worker returned an invalid result", exc) from exc
        if kind == "ok":
            return ExecutionResult(value)
        if kind == "entrypoint":
            raise EntrypointError(value)
        if kind == "error":
            raise ExecutionError(value)
        raise ExecutionError("Worker returned an unknown result type")


def _apply_linux_limits(cpu_seconds: int, memory_mb: int | None) -> None:
    import resource

    requested = [
        (resource.RLIMIT_CPU, cpu_seconds),
        (resource.RLIMIT_FSIZE, _MAX_OUTPUT_BYTES),
        (resource.RLIMIT_NOFILE, 64),
        (resource.RLIMIT_CORE, 0),
    ]
    if memory_mb is not None:
        requested.append((resource.RLIMIT_AS, memory_mb * 1024 * 1024))

    for kind, limit in requested:
        inherited = [cap for cap in resource.getrlimit(kind) if cap != resource.RLIM_INFINITY]
        limit = min([limit, *inherited])
        resource.setrlimit(kind, (limit, limit))


def _signal_worker(process: asyncio.subprocess.Process, *, force: bool) -> None:
    with suppress(ProcessLookupError):
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL if force else signal.SIGTERM)
        elif process.returncode is None:
            if force:
                process.kill()
            else:
                process.terminate()


async def _stop_worker(process: asyncio.subprocess.Process) -> None:
    try:
        if process.returncode is None:
            _signal_worker(process, force=False)
            with suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), _TERMINATION_GRACE)
    finally:
        _signal_worker(process, force=True)
        await process.wait()


def invoke_project(sources: dict[str, str], module_name: str, attr: str, args: dict[str, Any]) -> Any:
    from licensing.virtual_package import VirtualPackage

    entrypoint = f"{module_name}.{attr}"
    if not attr.isidentifier() or attr.startswith("_"):
        raise EntrypointError(f"Unknown entrypoint: {entrypoint}")

    with VirtualPackage(sources) as package:
        try:
            module = package.import_module(module_name)
        except ModuleNotFoundError as exc:
            if exc.name == module_name:
                raise EntrypointError(f"Unknown entrypoint: {entrypoint}") from exc
            raise
        if not package.owns_module(module_name, module):
            raise EntrypointError(f"Unknown entrypoint: {entrypoint}")

        namespace = vars(module)
        exports = namespace.get("__exported__")
        if type(exports) not in (tuple, list, set, frozenset) or not any(
            type(name) is str and name == attr for name in exports
        ):
            raise EntrypointError(f"Unknown entrypoint: {entrypoint}")

        func = namespace.get(attr)
        if not inspect.isfunction(func) or func.__module__ != module.__name__:
            raise EntrypointError(f"Unknown entrypoint: {entrypoint}")
        result = func(**args)
        if inspect.isawaitable(result):

            async def resolve() -> Any:
                return await result

            return asyncio.run(resolve())
        return result


def _worker_main() -> None:
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as protocol, open(os.devnull, "wb") as discard:
        os.dup2(discard.fileno(), sys.stdout.fileno())
        try:
            func = pickle.load(sys.stdin.buffer)
            result = json.dumps(["ok", func()])
        except EntrypointError as exc:
            result = json.dumps(["entrypoint", str(exc)])
        except Exception as exc:
            result = json.dumps(["error", str(exc) or exc.__class__.__name__])
        protocol.write(result.encode("utf-8"))


ThreadExecutor = ProcessExecutor


def default_executor() -> Executor:
    return ProcessExecutor()
