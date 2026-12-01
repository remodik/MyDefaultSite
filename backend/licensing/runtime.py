"""Mode B (remote execution) engine.

Each ``execute`` call mounts the license's cached sources as a natural package
in a dedicated worker, resolves ``entrypoint`` (``module.func``), and returns
a JSON result within a timeout. Calls are serialised within each API process
to bound concurrent worker resource consumption.

Caches are invalidated immediately on suspend/revoke (``invalidate_license``)
and on file/override changes (``invalidate_project`` / ``invalidate_license``).
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import threading
import time
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from licensing.executor import (
    EntrypointError,
    ExecutionError,
    ExecutionTimeout,
    default_executor,
    invoke_project,
)
from licensing.models import LicProjectFile


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


CACHE_TTL_SECONDS = _int_env("LICENSING_RUNTIME_CACHE_TTL", 300)
EXEC_TIMEOUT_SECONDS = float(_int_env("LICENSING_EXEC_TIMEOUT", 5))


class ModuleDisabledError(Exception):
    """The entrypoint's module exists but is disabled for this license."""


def signature_for(files: list[LicProjectFile]) -> str:
    parts = sorted(f"{f.id}:{f.version}" for f in files)
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


@dataclass
class _Cached:
    project_id: int
    signature: str
    sources: dict[str, str]
    module_map: dict[str, str]  # dotted -> relative_path (effective files only)
    created_at: float = field(default_factory=time.monotonic)

    def expired(self) -> bool:
        return (time.monotonic() - self.created_at) > CACHE_TTL_SECONDS


class ProjectRuntime:
    def __init__(self) -> None:
        self._cache: dict[int, _Cached] = {}
        self._cache_lock = threading.Lock()
        self._exec_lock = asyncio.Lock()
        self._executor = default_executor()

    # -- source cache ------------------------------------------------------- #
    def get_or_build(
        self,
        license_id: int,
        project_id: int,
        signature: str,
        sources: dict[str, str],
        module_map: dict[str, str],
    ) -> _Cached:
        with self._cache_lock:
            cached = self._cache.get(license_id)
            if cached and cached.signature == signature and not cached.expired():
                return cached
            cached = _Cached(project_id, signature, sources, module_map)
            self._cache[license_id] = cached
            return cached

    def invalidate_license(self, license_id: int) -> None:
        with self._cache_lock:
            self._cache.pop(license_id, None)

    def invalidate_project(self, project_id: int) -> None:
        with self._cache_lock:
            for lid in [lid for lid, c in self._cache.items() if c.project_id == project_id]:
                self._cache.pop(lid, None)

    # -- execution ---------------------------------------------------------- #
    async def call(
        self,
        cached: _Cached,
        entrypoint: str,
        args: dict[str, Any],
        all_module_map: dict[str, str],
        timeout: float = EXEC_TIMEOUT_SECONDS,
    ) -> Any:
        module_dotted, attr = _split_entrypoint(entrypoint)
        if module_dotted not in cached.module_map:
            if module_dotted in all_module_map:
                raise ModuleDisabledError(module_dotted)
            raise EntrypointError(f"Unknown module: {module_dotted}")

        invoke = partial(invoke_project, cached.sources, module_dotted, attr, args)
        async with self._exec_lock:
            result = await self._executor.run_async(invoke, timeout)
            return result.value


def _split_entrypoint(entrypoint: str) -> tuple[str, str]:
    module_dotted, _, attr = entrypoint.rpartition(".")
    if not module_dotted or any(
        not name.isidentifier() or name.startswith("_") for name in entrypoint.split(".")
    ):
        raise EntrypointError("Entrypoint must use public Python names in 'module.function' form")
    return module_dotted, attr


runtime = ProjectRuntime()

__all__ = [
    "runtime",
    "ProjectRuntime",
    "EntrypointError",
    "ModuleDisabledError",
    "ExecutionError",
    "ExecutionTimeout",
    "signature_for",
    "EXEC_TIMEOUT_SECONDS",
]
