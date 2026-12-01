"""Блокировка команд Discord-бота, когда модуль выключен админом.

Проблема: в режиме local код уже загружен, коги зарегистрированы, и бот
продолжает выполнять команды, даже если вы выключили модуль в панели или
приостановили лицензию — обработчики держат прямые ссылки на функции.

Решение: ставим в бота глобальную проверку. Перед каждой командой смотрим, из
какого модуля пришёл её callback (``callback.__module__`` — наш загрузчик
монтирует файлы проекта под их натуральными именами, поэтому имя совпадает с
модулем проекта). Если модуль принадлежит лицензированному проекту и сейчас
выключен — команда не выполняется, а пользователю уходит сообщение.

Код самого бота (не из проекта) проверка не трогает — она для него прозрачна.

Поддерживаются disnake, py-cord и discord.py 2.x: библиотеки различаются API
для слэш-команд, поэтому ставим все доступные хуки (duck typing, ни один
discord-пакет не импортируется).
"""

from __future__ import annotations

import inspect
import logging
import sys
from functools import partial
from typing import Any, Callable, Iterator
from weakref import WeakKeyDictionary, ref

log = logging.getLogger("licensed_loader")

__all__ = ["attach", "uninstall"]

_OWNER_ATTR = "__licensed_loader_owner__"
_PATCH_ATTR = "__licensed_loader_patch__"
_MISSING = object()
_attached = WeakKeyDictionary()


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _component_owner(obj: Any) -> str | None:
    owner = getattr(obj, _OWNER_ATTR, None)
    if owner is None:
        owner = getattr(getattr(obj, "custom_id", None), _OWNER_ATTR, None)
    return owner


def _owner_modules(obj: Any) -> Iterator[str]:
    seen = set()
    while obj is not None and id(obj) not in seen:
        seen.add(id(obj))
        for module in (_component_owner(obj), getattr(obj, "__module__", type(obj).__module__)):
            if isinstance(module, str):
                yield module
        if isinstance(obj, partial):
            obj = obj.func
        else:
            wrapped = getattr(obj, "__wrapped__", None)
            if wrapped is None and callable(obj) and inspect.getattr_static(obj, "callback", None) is not None:
                wrapped = obj.callback
            obj = wrapped


def _command_objects(target: Any) -> tuple[Any, ...]:
    cmd = getattr(target, "command", None) or getattr(target, "application_command", None) or target
    return tuple(getattr(cmd, attr, None) for attr in ("callback", "_callback", "func", "cog"))


async def _reply(target: Any, message: str) -> None:
    """Ответить и на интеракцию, и на обычный ctx."""
    response = getattr(target, "response", None)
    if response is not None and hasattr(response, "send_message"):
        try:
            done = getattr(response, "is_done", None)
            if callable(done) and done():
                followup = getattr(target, "followup", None)
                if followup is not None:
                    await followup.send(message, ephemeral=True)
                    return
            await response.send_message(message, ephemeral=True)
            return
        except Exception as exc:  # noqa: BLE001
            log.debug("licensed_loader: не удалось ответить на интеракцию: %s", exc)

    send = getattr(target, "send", None)
    if callable(send):
        try:
            await send(message)
        except Exception as exc:  # noqa: BLE001
            log.debug("licensed_loader: не удалось отправить сообщение: %s", exc)


def _discord_lib(bot: Any) -> Any | None:
    """Найти discord-библиотеку, не импортируя её (disnake / discord / py-cord)."""
    root = type(bot).__module__.split(".")[0]
    candidates = [root, "disnake", "discord"]
    for name in candidates:
        lib = sys.modules.get(name)
        if lib is not None and getattr(lib, "ui", None) is not None:
            return lib
    return None


class _Patch:
    def __init__(self, target: Any, name: str, original: Any, wrap: Callable) -> None:
        self.target = target
        self.name = name
        self.saved = vars(target).get(name, _MISSING)
        self.guards: list[_Guard] = []
        self.wrapper = wrap(original, self.guards)
        setattr(self.wrapper, _PATCH_ATTR, self)
        setattr(target, name, self.wrapper)

    def remove(self, guard: _Guard) -> None:
        self.guards.remove(guard)
        if self.guards or getattr(self.target, self.name, None) is not self.wrapper:
            return
        if self.saved is _MISSING:
            delattr(self.target, self.name)
        else:
            setattr(self.target, self.name, self.saved)


class _Guard:
    def __init__(self, bot: Any, project: Any, message: str | None, stale_after: float, on_denied: Callable | None):
        self.bot = bot
        self.project = ref(project, self.uninstall)
        self.message = message
        self.stale_after = stale_after
        self.on_denied = on_denied
        self.hooks: list[str] = []
        self.patches: list[_Patch] = []
        self.cleanup: list[Callable] = []
        self.active = True

    def owns(self, module: str) -> bool:
        project = self.project()
        return self.active and project is not None and project.owns_module(module)

    async def command_allowed(self, target: Any) -> bool:
        return await self.allowed(target, _command_objects(target))

    async def allowed(self, target: Any, objects: tuple[Any, ...]) -> bool:
        project = self.project()
        if not self.active or project is None:
            return True

        modules = dict.fromkeys(
            module for obj in objects for module in _owner_modules(obj) if project.owns_module(module)
        )
        if not modules:
            return True
        owner = next(iter(modules))
        try:
            await project.ensure_fresh(self.stale_after)
            for module in modules:
                if not project.module_allowed(module):
                    owner = module
                    break
            else:
                return self.active
        except Exception:
            log.exception("licensed_loader: ошибка проверки лицензии модуля %s", owner)

        try:
            if self.on_denied is not None:
                await _maybe_await(self.on_denied(target, owner))
            else:
                message = self.message or getattr(project, "denial_message", "Модуль недоступен.")
                await _reply(target, message)
        except Exception:
            log.exception("licensed_loader: ошибка уведомления об отказе для модуля %s", owner)
        log.info("licensed_loader: доступ к модулю %s заблокирован", owner)
        return False

    def patch(self, target: Any, name: str, wrap: Callable) -> None:
        original = getattr(target, name, None)
        patch = getattr(original, _PATCH_ATTR, None)
        if patch is None or patch.target is not target or patch.name != name:
            patch = _Patch(target, name, original, wrap)
        patch.guards.append(self)
        self.patches.append(patch)

    def register_check(self, add_name: str, remove_name: str, hook: str, **kwargs: bool) -> None:
        add_check = getattr(self.bot, add_name, None)
        if not callable(add_check):
            return
        check = self.command_allowed
        try:
            add_check(check, **kwargs)
        except Exception:
            log.exception("licensed_loader: не удалось добавить проверку через %s", add_name)
            return
        self.hooks.append(hook)
        remove_check = getattr(self.bot, remove_name, None)
        if callable(remove_check):
            self.cleanup.append(partial(remove_check, check, **kwargs))

    def uninstall(self, _project_ref=None) -> None:
        self.active = False
        for undo in self.cleanup:
            try:
                undo()
            except Exception:
                log.exception("licensed_loader: не удалось удалить проверку Discord")
        self.cleanup.clear()
        for patch in reversed(self.patches):
            patch.remove(self)
        self.patches.clear()
        self.bot = None
        self.on_denied = None


async def _components_allowed(guards: list[_Guard], interaction: Any, *objects: Any) -> bool:
    client = getattr(interaction, "client", None) or getattr(interaction, "bot", None)
    for guard in tuple(guards):
        if client is None or client is guard.bot:
            if not await guard.allowed(interaction, objects):
                return False
    return True


class _OwnedCustomID(str):
    """Keep slotted disnake modals' owner metadata with the unchanged wire ID."""


def _set_owner(component: Any, owner: str) -> None:
    try:
        setattr(component, _OWNER_ATTR, owner)
    except AttributeError:
        custom_id = _OwnedCustomID(component.custom_id)
        setattr(custom_id, _OWNER_ATTR, owner)
        component.custom_id = custom_id


def _component_init(original, guards):
    def init(component, *args, **kwargs):
        original(component, *args, **kwargs)
        if _component_owner(component) is not None:
            return
        frame = sys._getframe(1)
        while frame is not None:
            module = frame.f_globals.get("__name__")
            if module and any(guard.owns(module) for guard in guards):
                _set_owner(component, module)
                break
            frame = frame.f_back
    return init


def _view_dispatch(original, guards):
    async def dispatch(view, item, interaction, *args, **kwargs):
        if await _components_allowed(guards, interaction, view, item, getattr(item, "callback", None)):
            return await original(view, item, interaction, *args, **kwargs)
        return None
    return dispatch


async def _modal_allowed(guards: list[_Guard], modal: Any, interaction: Any) -> bool:
    return await _components_allowed(
        guards, interaction, modal, getattr(modal, "callback", None), getattr(modal, "on_submit", None)
    )


def _modal_dispatch(original, guards):
    async def dispatch(modal, interaction, *args, **kwargs):
        if await _modal_allowed(guards, modal, interaction):
            return await original(modal, interaction, *args, **kwargs)
        stop = getattr(modal, "stop", None) or getattr(modal, "_stop_listening", None)
        if callable(stop):
            stop()
        return None
    return dispatch


def _modal_store_dispatch(original, guards):
    async def dispatch(store, user_id, custom_id, interaction, *args, **kwargs):
        modal = store._modals.get((user_id, custom_id))
        if modal is not None and not await _modal_allowed(guards, modal, interaction):
            if store._modals.get((user_id, custom_id)) is modal:
                store.remove_modal(modal, user_id)
            return None
        return await original(store, user_id, custom_id, interaction, *args, **kwargs)
    return dispatch


def _patch_components(guard: _Guard) -> None:
    lib = _discord_lib(guard.bot)
    if lib is None:
        return
    ui = lib.ui
    view = getattr(ui, "View", None)
    if callable(getattr(view, "_scheduled_task", None)):
        guard.patch(view, "__init__", _component_init)
        guard.patch(view, "_scheduled_task", _view_dispatch)
        guard.hooks.append("components")

    modal = getattr(ui, "Modal", None)
    if callable(getattr(modal, "_scheduled_task", None)):
        guard.patch(modal, "__init__", _component_init)
        guard.patch(modal, "_scheduled_task", _modal_dispatch)
        guard.hooks.append("modals")
    elif modal is not None:
        modal_module = sys.modules.get(modal.__module__)
        store = getattr(modal_module, "ModalStore", None)
        if callable(getattr(store, "dispatch", None)):
            guard.patch(modal, "__init__", _component_init)
            guard.patch(store, "dispatch", _modal_store_dispatch)
            guard.hooks.append("modals")


def _tree_check(original, guards):
    async def check(interaction):
        if original is not None and await _maybe_await(original(interaction)) is False:
            return False
        for guard in tuple(guards):
            if not await guard.command_allowed(interaction):
                return False
        return True
    return check


def attach(
    bot: Any,
    project: Any,
    *,
    message: str | None = None,
    stale_after: float = 60.0,
    on_denied: Callable[[Any, str], Any] | None = None,
) -> list[str]:
    """Install command and component checks for a project on a Discord bot."""
    guards = _attached.setdefault(project, [])
    for existing in guards:
        if existing.bot is bot:
            return list(existing.hooks)

    guard = _Guard(bot, project, message, stale_after, on_denied)
    try:
        guard.register_check("add_check", "remove_check", "prefix")
        guard.register_check(
            "add_app_command_check", "remove_app_command_check", "app_commands",
            slash_commands=True, user_commands=True, message_commands=True,
        )
        tree = getattr(bot, "tree", None)
        if tree is not None and "app_commands" not in guard.hooks:
            guard.patch(tree, "interaction_check", _tree_check)
            guard.hooks.append("tree")
        _patch_components(guard)
    except Exception:
        guard.uninstall()
        raise

    guards.append(guard)
    if guard.hooks:
        log.info("licensed_loader: проверка лицензии активна (%s)", ", ".join(guard.hooks))
    else:
        log.warning("licensed_loader: не удалось установить проверку лицензии на бота (%s)", type(bot).__name__)
    return list(guard.hooks)


def uninstall(project: Any) -> None:
    """Remove this project's hooks, restoring methods once the last guard leaves."""
    for guard in _attached.pop(project, ()):
        guard.uninstall()
