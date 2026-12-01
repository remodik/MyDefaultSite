"""The public ``LicensedProject`` façade — one universal wrapper for both modes.

Mode A (``local``): fetch an encrypted archive, decrypt it in memory, mount it
as a virtual package, and use it like any local package. Mode B (``remote``):
send ``entrypoint`` + kwargs to the server and get back only the result.

The same object supports both; only ``mode`` (and, for local, whether you call
functions on the package vs. via :meth:`call`) differs. A background loop
re-validates the license every ``revalidate_interval`` seconds and, on an
explicit revoke, blocks further use without crashing the host bot.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from contextlib import suppress
from httpx import AsyncClient
from typing import Any, Callable

from . import _http, crypto
from .exceptions import (
    DecryptionError,
    InvalidServerResponse,
    LicensedLoaderError,
    LicenseError,
    LicenseRevoked,
    ServerUnavailable,
)
from .fingerprint import hardware_fingerprint as detect_hardware_fingerprint
from .loader import LoadedPackage, _natural_name

log = logging.getLogger("licensed_loader")


class LicensedProject:
    def __init__(
        self,
        license_key: str,
        server_url: str,
        project_slug: str,
        *,
        mode: str = "local",
        hardware_fingerprint: str | None = None,
        client_version: str | None = None,
        revalidate_interval: int = 900,
        http_timeout: float = 10.0,
        retries: int = 3,
        verify_ssl: bool = True,
        allow_insecure: bool = False,
        on_revoke: Callable[[], None] | None = None,
        anti_debug: bool = True,
        denial_message: str = (
            "Этот модуль недоступен: требуется оплата или продление лицензии. "
            "Свяжитесь с администратором."
        ),
    ) -> None:
        if mode not in ("local", "remote"):
            raise ValueError("mode must be 'local' or 'remote'")
        _http.validate_options(server_url, verify_ssl=verify_ssl, allow_insecure=allow_insecure, retries=retries)
        self.license_key = license_key
        self.server_url = server_url
        self.project_slug = project_slug
        self.mode = mode
        self.hardware_fingerprint = (
            detect_hardware_fingerprint() if hardware_fingerprint is None else hardware_fingerprint
        )
        self.client_version = client_version
        self.revalidate_interval = revalidate_interval
        self.http_timeout = http_timeout
        self.retries = retries
        self.verify_ssl = verify_ssl
        self.allow_insecure = allow_insecure
        self.on_revoke = on_revoke
        self.anti_debug = anti_debug
        self.denial_message = denial_message

        self._package: LoadedPackage | None = None
        self._http_client: AsyncClient | None = None
        self._close_generation = 0
        self._blocked = False
        self._revalidate_task: asyncio.Task | None = None
        self._payload_received_at: float | None = None
        self._project_modules: set[str] = set()
        self._enabled_modules: set[str] = set()
        self._last_validate: float | None = None
        self._revalidate_lock = asyncio.Lock()
        self._validation_loop: asyncio.AbstractEventLoop | None = None
        self._validation_generation = 0
        self._status: str | None = None

    # -- helpers ------------------------------------------------------------ #
    def _guard(self) -> None:
        if self._blocked:
            raise LicenseRevoked("License is no longer valid; access blocked")

    def _base_payload(self) -> dict[str, Any]:
        return {
            "license_key": self.license_key,
            "project_slug": self.project_slug,
            "hardware_fingerprint": self.hardware_fingerprint,
        }

    async def _post_json(
        self, path: str, payload: dict[str, Any], *, retries: int | None = None,
    ) -> dict[str, Any]:
        if self._http_client is None:
            self._http_client = _http.new_client(self.server_url, timeout=self.http_timeout, verify_ssl=self.verify_ssl)
        return await _http.post_json(
            self.server_url, path, payload, retries=self.retries if retries is None else retries,
            verify_ssl=self.verify_ssl, allow_insecure=self.allow_insecure, client=self._http_client,
        )

    def _check_debugger(self) -> None:
        """Coarse anti-tamper: warn if a tracer/debugger is attached or if an
        unusually long pause happened between receiving code and using it."""
        if not self.anti_debug:
            return
        if sys.gettrace() is not None:
            log.warning("licensed_loader: a debugger/tracer is attached")
        if self._payload_received_at is not None:
            gap = time.monotonic() - self._payload_received_at
            if gap > 30:
                log.warning("licensed_loader: %.0fs between fetch and first use (single-stepping?)", gap)

    # -- Mode A: local ------------------------------------------------------ #
    async def load(self) -> LoadedPackage:
        """Fetch, decrypt and mount the project; return the importable package.

        Raises :class:`LicenseError` if the server denies access, or
        :class:`ServerUnavailable` if it cannot be reached.
        """
        self._guard()
        if self.mode != "local":
            raise LicensedLoaderError("Archive loading is only available in local mode")
        generation = self._close_generation
        payload = dict(self._base_payload())
        payload["client_version"] = self.client_version

        data = await self._post_json("/api/v1/project/fetch", payload)
        received_at = time.monotonic()
        try:
            plaintext = crypto.decrypt_archive(data["archive"], self.license_key, self.project_slug)
            sources = json.loads(plaintext)["files"]
            if not isinstance(sources, dict) or not all(
                isinstance(path, str) and isinstance(source, str) for path, source in sources.items()
            ):
                raise TypeError("Archive files must map paths to source strings")
        except (KeyError, TypeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise DecryptionError("Malformed project archive or manifest") from exc

        self._guard()
        if generation != self._close_generation:
            raise LicensedLoaderError("Project closed while loading the archive")
        new_package = LoadedPackage(sources, guard=self._guard)
        old_package, self._package = self._package, new_package
        if old_package is not None:
            old_package.unload()

        roots = new_package.top_level
        self._project_modules = {
            name for path in sources
            if (name := _natural_name(path)[0]).partition(".")[0] in roots
        }
        self._enabled_modules = set(self._project_modules)
        self._last_validate = None
        self._payload_received_at = received_at

        self._start_revalidation()
        self._check_debugger()
        return new_package

    @property
    def package(self) -> LoadedPackage:
        self._guard()
        if self._package is None:
            raise LicensedLoaderError("Project not loaded; await project.load() first")
        return self._package

    # -- Mode B: remote ----------------------------------------------------- #
    async def call(self, entrypoint: str, **kwargs: Any) -> Any:
        """Invoke ``entrypoint`` (``"module.function"``).

        In ``remote`` mode this runs on the server and returns only the result.
        In ``local`` mode it resolves and calls the function in the loaded
        package (loading it first if necessary).
        """
        self._guard()
        if self.mode == "remote":
            payload = dict(self._base_payload())
            payload.update({
                "entrypoint": entrypoint,
                "args": kwargs,
                "client_version": self.client_version,
            })
            data = await self._post_json("/api/v1/project/execute", payload)
            self._payload_received_at = time.monotonic()
            self._check_debugger()
            return data.get("result")

        # local mode
        if self._package is None:
            await self.load()
        module_dotted, _, attr = entrypoint.rpartition(".")
        if not module_dotted:
            raise ValueError("entrypoint must be 'module.function'")
        module = self.package.import_module(module_dotted)
        func = getattr(module, attr, None)
        if func is None or not callable(func):
            raise AttributeError(f"Unknown entrypoint: {entrypoint}")
        result = func(**kwargs)
        if asyncio.iscoroutine(result):
            result = await result
        return result

    # -- revalidation ------------------------------------------------------- #
    def _start_revalidation(self) -> None:
        if self.revalidate_interval <= 0 or self._revalidate_task is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._revalidate_task = loop.create_task(self._revalidation_loop())

    def start_revalidation(self) -> None:
        """(Re)start the revalidation loop in the *current* event loop.

        Idempotent. Needed when :meth:`load` ran in a throw-away loop — e.g. a
        synchronous py-cord ``load_extension`` before ``bot.run()`` — because
        the background task dies with that loop. Call it once the real loop is
        running (the generated Discord extension does this on ``on_ready``).
        """
        if self.revalidate_interval <= 0 or self._blocked:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop yet; load()/this will be called again later

        task = self._revalidate_task
        if task is not None:
            try:
                alive = not task.done() and task.get_loop() is running
            except RuntimeError:  # noqa: BLE001 - loop already closed
                alive = False
            if alive:
                return
            with suppress(Exception):
                task.cancel()
            self._revalidate_task = None

        self._start_revalidation()

    async def _revalidation_loop(self) -> None:
        while not self._blocked:
            try:
                await asyncio.sleep(self.revalidate_interval)
                await self.ensure_fresh(self.revalidate_interval)
            except Exception as exc:  # noqa: BLE001
                log.debug("licensed_loader: revalidation error: %s", exc)

    def _invalid_validation(self) -> bool:
        self._last_validate = time.monotonic()
        self._enabled_modules.clear()
        log.warning("licensed_loader: invalid license validation response")
        return False

    async def _validate_locked(self) -> bool:
        try:
            data = await self._post_json("/api/v1/project/validate", self._base_payload(), retries=min(self.retries, 1))
        except InvalidServerResponse:
            return self._invalid_validation()
        except ServerUnavailable:
            log.debug("licensed_loader: revalidation skipped (server unavailable)")
            return not self._blocked
        except LicenseError:
            self._block()
            return False
        finally:
            self._validation_generation += 1

        valid = data.get("valid")
        status = data.get("status")
        if valid is False:
            self._block(status if isinstance(status, str) else None)
            return False
        if valid is not True:
            return self._invalid_validation()
        modules = data.get("modules")
        if self.mode == "local" and (
            not isinstance(modules, list) or not all(isinstance(name, str) and name.strip() for name in modules)
        ):
            return self._invalid_validation()

        self._last_validate = time.monotonic()
        self._status = status if isinstance(status, str) else None
        if self.mode == "local":
            self._enabled_modules = set(modules)
        return True

    def _block(self, status: str | None = None) -> None:
        self._blocked = True
        self._status = status or "revoked"
        self._enabled_modules = set()
        log.warning("licensed_loader: license revoked/invalid — blocking further use")
        if self._package is not None:
            self._package.unload()
            self._package = None
        if self.on_revoke is not None:
            try:
                self.on_revoke()
            except Exception:  # noqa: BLE001
                pass

    # -- module gating ------------------------------------------------------ #
    @property
    def status(self) -> str | None:
        """Last known license status ('active' / 'suspended' / 'revoked' / …)."""
        return self._status

    def owns_module(self, dotted: str | None) -> bool:
        """Is ``dotted`` a module of this licensed project (not host bot code)?"""
        if not dotted:
            return False
        if dotted in self._project_modules:
            return True
        # A submodule of a project package, e.g. "economy.core" under "economy".
        return any(dotted.startswith(m + ".") for m in self._project_modules)

    def module_allowed(self, dotted: str | None) -> bool:
        """May ``dotted`` run right now?

        Host bot modules are outside the project's licensing checks.
        """
        if not self.owns_module(dotted):
            return True
        if self._blocked:
            return False
        assert dotted is not None
        if dotted in self._enabled_modules:
            return True
        return any(dotted.startswith(m + ".") for m in self._enabled_modules)

    async def ensure_fresh(self, max_age: float = 60.0) -> None:
        """Revalidate if the cached state is older than ``max_age`` seconds.

        Cheap gate for per-command checks: keeps reaction to an admin toggle
        within ``max_age`` without polling the server on every interaction.
        """
        if self._blocked or self._is_fresh(max_age):
            return
        validation = self._validation_generation
        generation = self._close_generation
        async with self._validation_lock():
            if (
                self._blocked or self._is_fresh(max_age)
                or validation != self._validation_generation or generation != self._close_generation
            ):
                return
            await self._validate_locked()

    def _is_fresh(self, max_age: float) -> bool:
        last_validate = self._last_validate
        return last_validate is not None and time.monotonic() - last_validate < max_age

    def _validation_lock(self) -> asyncio.Lock:
        if self._validation_loop is not None and self._validation_loop.is_closed():
            self._revalidate_lock = asyncio.Lock()
        self._validation_loop = asyncio.get_running_loop()
        return self._revalidate_lock

    async def revalidate_now(self) -> bool:
        """Force an immediate revalidation. Returns True if still valid."""
        generation = self._close_generation
        async with self._validation_lock():
            if self._blocked or generation != self._close_generation:
                return False
            return await self._validate_locked()

    def attach_discord(
        self,
        bot: Any,
        *,
        message: str | None = None,
        stale_after: float = 60.0,
        on_denied: Callable[[Any, str], Any] | None = None,
    ) -> list[str]:
        """Заблокировать команды бота, когда модуль выключен админом.

        Ставит глобальную проверку: команды из модулей этого проекта не
        выполняются, если модуль выключен или лицензия неактивна — вместо
        этого пользователю уходит ``message``. Чужие команды не затрагиваются.
        """
        from .discord_guard import attach

        return attach(
            bot, self, message=message, stale_after=stale_after, on_denied=on_denied
        )

    async def _close_connections(self) -> None:
        task, self._revalidate_task = self._revalidate_task, None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        async with self._validation_lock():
            client, self._http_client = self._http_client, None
            if client is not None:
                await client.aclose()

    async def aclose(self) -> None:
        """Stop revalidation, close the HTTP client, and remove Discord hooks and project modules."""
        from .discord_guard import uninstall

        self._close_generation += 1
        try:
            await self._close_connections()
        finally:
            try:
                uninstall(self)
            finally:
                package, self._package = self._package, None
                if package is not None:
                    package.unload()
                self._enabled_modules.clear()
                self._last_validate = None

    async def __aenter__(self) -> "LicensedProject":
        if self.mode == "local":
            try:
                await self.load()
            except (Exception, asyncio.CancelledError):
                if self._package is None:
                    await self.aclose()
                raise
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()
