"""Build an importable, in-memory package from decrypted project sources.

Modules keep their natural top-level names. The project finder runs after
the host's finders, and each instance tracks the origin of its own modules.
Sources live only in memory.
"""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.util
import sys
import threading
from types import ModuleType
from typing import Callable, Iterable
from uuid import uuid4

_lock = threading.Lock()
_RESERVED_MODULES = sys.stdlib_module_names | {
    "licensed_loader", __package__, "httpx", "cryptography", "discord", "disnake", "nextcord",
}


def _natural_name(relative_path: str) -> tuple[str, bool]:
    path = relative_path.replace("\\", "/").strip("/")
    if not path.endswith(".py"):
        return "", False
    if path == "__init__.py" or path.endswith("/__init__.py"):
        dotted = "" if path == "__init__.py" else path.removesuffix("/__init__.py").replace("/", ".")
        return dotted.strip("."), True
    dotted = path.removesuffix(".py").replace("/", ".")
    return dotted.strip("."), False


def _parent_prefixes(dotted: str) -> list[str]:
    parts = dotted.split(".")
    return [".".join(parts[:i]) for i in range(1, len(parts))]


class _InMemoryLoader(importlib.abc.Loader):
    def __init__(self, modules: dict[str, tuple[str, bool]]) -> None:
        self._modules = modules

    def create_module(self, spec):
        return None

    def exec_module(self, module: ModuleType) -> None:
        entry = self._modules.get(module.__name__)
        if entry is None:
            raise ImportError(f"Project module {module.__name__!r} has been unloaded")
        source, _ = entry
        origin = getattr(module.__spec__, "origin", None) or module.__name__
        exec(compile(source, origin, "exec"), module.__dict__)  # noqa: S102


class _MetaFinder(importlib.abc.MetaPathFinder):
    def __init__(self, modules: dict[str, tuple[str, bool]], instance_id: str) -> None:
        self._modules = modules
        self._origin_prefix = f"<licensed:{instance_id}:"

    def owns_spec(self, spec) -> bool:
        origin = getattr(spec, "origin", None)
        return isinstance(origin, str) and origin.startswith(self._origin_prefix)

    def find_spec(self, fullname: str, path: Iterable[str] | None = None, target=None):
        if fullname.partition(".")[0] in _RESERVED_MODULES:
            return None
        entry = self._modules.get(fullname)
        if entry is None:
            return None
        parent = fullname.rpartition(".")[0]
        if parent and not self.owns_spec(getattr(sys.modules.get(parent), "__spec__", None)):
            return None
        if target is not None and not self.owns_spec(getattr(target, "__spec__", None)):
            return None
        _, is_package = entry
        spec = importlib.util.spec_from_loader(
            fullname, _InMemoryLoader(self._modules),
            origin=f"{self._origin_prefix}{fullname}>", is_package=is_package,
        )
        if is_package and spec is not None:
            spec.submodule_search_locations = []
        return spec


class LoadedPackage:
    """The object returned by ``LicensedProject.load()``.

    Access the project's top-level modules as attributes, e.g. ``pkg.core`` or
    ``pkg.economy.core``. After the license is revoked (detected by
    revalidation) any further access raises :class:`LicenseRevoked`.
    """

    def __init__(self, sources: dict[str, str], guard: Callable[[], None] | None = None) -> None:
        self._instance_id = uuid4().hex
        self._modules: dict[str, tuple[str, bool]] = {}
        self._top_level: set[str] = set()
        self._guard = guard or (lambda: None)
        self._build(sources)
        self._finder = _MetaFinder(self._modules, self._instance_id)
        self._installed = False
        self.install()

    def _build(self, sources: dict[str, str]) -> None:
        for rel_path, source in sources.items():
            dotted, is_pkg = _natural_name(rel_path)
            root = dotted.partition(".")[0]
            if not root or root in _RESERVED_MODULES:
                continue
            self._modules[dotted] = (source, is_pkg)
            self._top_level.add(root)
        synthetic: dict[str, tuple[str, bool]] = {}
        for name in list(self._modules):
            for prefix in _parent_prefixes(name):
                if prefix not in self._modules and prefix not in synthetic:
                    synthetic[prefix] = ("", True)
        self._modules.update(synthetic)

    def install(self) -> None:
        with _lock:
            if not self._installed:
                sys.meta_path.append(self._finder)
                self._installed = True

    def unload(self) -> None:
        """Remove the finder and purge the project's modules from memory."""
        with _lock:
            if self._finder in sys.meta_path:
                sys.meta_path.remove(self._finder)
            self._installed = False
            for name, mod in sys.modules.copy().items():
                if self._finder.owns_spec(getattr(mod, "__spec__", None)) and sys.modules.get(name) is mod:
                    sys.modules.pop(name, None)
            self._modules.clear()
            self._top_level.clear()

    @property
    def top_level(self) -> set[str]:
        return set(self._top_level)

    def import_module(self, dotted: str) -> ModuleType:
        self._guard()
        if dotted not in self._modules:
            raise ModuleNotFoundError(f"No module {dotted!r} in this project", name=dotted)
        for name in [*_parent_prefixes(dotted), dotted]:
            if name in sys.modules:
                spec = getattr(sys.modules[name], "__spec__", None)
            else:
                spec = importlib.util.find_spec(name)
            if not self._finder.owns_spec(spec):
                raise ModuleNotFoundError(f"Module {name!r} is unavailable to this project", name=name)
            module = importlib.import_module(name)
            if not self._finder.owns_spec(getattr(module, "__spec__", None)):
                raise ModuleNotFoundError(f"Module {name!r} belongs to another package", name=name)
        return module

    def __getattr__(self, name: str) -> ModuleType:
        if name.startswith("_"):
            raise AttributeError(name)
        if name in self._top_level:
            return self.import_module(name)
        self._guard()
        raise AttributeError(f"No top-level module {name!r} in this project")
