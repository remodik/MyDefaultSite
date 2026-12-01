import gc
import json
import sys
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock
from weakref import ref

import pytest

from licensed_loader import LicensedProject
from licensed_loader import discord_guard as guard
from licensed_loader.builder import build
from licensed_loader.loader import LoadedPackage

pytestmark = pytest.mark.anyio
MODULE = "guard_example_project"
KEY = "LL_synthetic_guard_test"
URL = "https://licensing.example.test"
SLUG = "guard-project"


@pytest.fixture
def anyio_backend():
    return "asyncio"


class Tree:
    async def interaction_check(self, _interaction):
        return True


class Bot:
    def __init__(self):
        self.tree = Tree()
        self.checks = []
        self.listeners = []

    def add_check(self, check):
        self.checks.append(check)

    def remove_check(self, check):
        self.checks.remove(check)

    def add_listener(self, listener, name):
        self.listeners.append((listener, name))

    def remove_listener(self, listener, name):
        self.listeners.remove((listener, name))


@pytest.fixture
def discord(monkeypatch):
    class View:
        async def _scheduled_task(self, item, interaction):
            return await item.callback(interaction)

    class Modal:
        __slots__ = ("custom_id", "runs", "stopped")

        def __init__(self, custom_id="modal"):
            self.custom_id = custom_id
            self.runs = 0
            self.stopped = False

        async def _scheduled_task(self, _interaction):
            self.runs += 1

        def _stop_listening(self):
            self.stopped = True

    lib = SimpleNamespace(ui=SimpleNamespace(View=View, Modal=Modal))
    monkeypatch.delitem(sys.modules, "disnake", raising=False)
    monkeypatch.setitem(sys.modules, "discord", lib)
    return lib.ui


def new_project(module=MODULE, source=""):
    project = LicensedProject(KEY, URL, SLUG, hardware_fingerprint="device", revalidate_interval=0)
    project._package = LoadedPackage({f"{module}.py": source})
    project._project_modules = {module}
    project.ensure_fresh = AsyncMock()
    return project


async def test_partial_and_wrapped_callbacks_and_plain_ui_are_guarded(discord):
    project = new_project(source="""
async def callback(_interaction):
    raise AssertionError("disabled callback ran")

def make_view(View):
    return View()

def make_modal(Modal):
    return Modal("owned-modal")
""")
    bot = Bot()
    denied = AsyncMock()
    project.attach_discord(bot, on_denied=denied)
    try:
        code = project.package.import_module(MODULE)
        interaction = SimpleNamespace(client=bot)
        host_view = discord.View()
        owned_view = code.make_view(discord.View)
        owned_modal = code.make_modal(discord.Modal)
        host_callback = AsyncMock()
        wrapped = partial(code.callback)

        async def wrapper(target):
            await wrapped(target)
        wrapper.__wrapped__ = wrapped

        interaction.command = SimpleNamespace(callback=wrapper)
        assert await bot.checks[0](interaction) is False
        assert await bot.tree.interaction_check(interaction) is False
        await host_view._scheduled_task(SimpleNamespace(callback=partial(wrapper)), interaction)
        await owned_view._scheduled_task(SimpleNamespace(callback=host_callback), interaction)
        await owned_modal._scheduled_task(interaction)

        assert getattr(owned_view, guard._OWNER_ATTR) == MODULE
        assert json.dumps(owned_modal.custom_id) == '"owned-modal"'
        assert owned_modal.runs == 0
        assert owned_modal.stopped
        host_callback.assert_not_called()
        assert denied.await_count == 5
        assert all(call.args == (interaction, MODULE) for call in denied.await_args_list)

        await host_view._scheduled_task(SimpleNamespace(callback=host_callback), interaction)
        host_callback.assert_awaited_once()
    finally:
        await project.aclose()


async def test_aclose_restores_exact_hooks_after_last_project(discord):
    bot = Bot()
    first = new_project()
    second = new_project("guard_other_project")
    original_view = vars(discord.View).copy()
    original_modal = vars(discord.Modal).copy()
    try:
        hooks = first.attach_discord(bot)
        assert first.attach_discord(bot) == hooks
        patched_view = discord.View._scheduled_task
        patched_modal = discord.Modal._scheduled_task
        second.attach_discord(bot)
        assert len(bot.checks) == 2
        assert discord.View._scheduled_task is patched_view
        await first.aclose()
        assert len(bot.checks) == 1
        assert discord.View._scheduled_task is patched_view
        assert discord.Modal._scheduled_task is patched_modal
        await second.aclose()
        assert vars(discord.View) == original_view
        assert vars(discord.Modal) == original_modal
        assert not bot.checks
        assert "interaction_check" not in vars(bot.tree)
    finally:
        await first.aclose()
        await second.aclose()


async def test_check_and_denial_errors_log_and_block_the_action(discord, caplog):
    project = new_project(source="async def action(interaction): raise AssertionError('disabled callback ran')")
    project.ensure_fresh.side_effect = RuntimeError("network check failed")
    bot = Bot()
    denied = AsyncMock(side_effect=RuntimeError("reply failed"))
    project.attach_discord(bot, on_denied=denied)
    try:
        action = project.package.import_module(MODULE).action
        command = SimpleNamespace(callback=partial(action))
        interaction = SimpleNamespace(client=bot, command=command)
        assert await bot.checks[0](interaction) is False
        await discord.View()._scheduled_task(command, interaction)
        assert denied.await_count == 2
        assert "network check failed" in caplog.text
        assert "reply failed" in caplog.text
    finally:
        await project.aclose()


async def test_pycord_modal_store_dispatch_is_guarded_and_restored(discord, monkeypatch):
    class Modal:
        def __init__(self):
            self.custom_id = "modal"
            self.callback = AsyncMock()

    class ModalStore:
        def __init__(self, modal):
            self._modals = {(1, modal.custom_id): modal}

        async def dispatch(self, user_id, custom_id, interaction):
            await self._modals[(user_id, custom_id)].callback(interaction)

        def remove_modal(self, modal, user_id):
            self._modals.pop((user_id, modal.custom_id))

    Modal.__module__ = "discord.ui.modal"
    monkeypatch.setitem(sys.modules, Modal.__module__, SimpleNamespace(ModalStore=ModalStore))
    monkeypatch.setattr(discord, "Modal", Modal)
    original = ModalStore.dispatch
    bot = Bot()
    project = new_project(source="def make_modal(Modal): return Modal()")
    project.attach_discord(bot)
    try:
        modal = project.package.import_module(MODULE).make_modal(Modal)
        store = ModalStore(modal)
        await store.dispatch(1, modal.custom_id, SimpleNamespace(client=bot))
        modal.callback.assert_not_called()
        assert not store._modals
    finally:
        await project.aclose()
    assert ModalStore.dispatch is original


async def test_guard_does_not_keep_project_alive(discord):
    original = discord.View._scheduled_task
    project = LicensedProject(KEY, URL, SLUG, hardware_fingerprint="device")
    bot = Bot()
    project.attach_discord(bot)
    project_ref = ref(project)
    del project
    gc.collect()
    assert project_ref() is None
    assert discord.View._scheduled_task is original
    assert not bot.checks


async def test_extension_installs_guard_before_creating_components(discord):
    project = new_project(source="def setup(bot): bot.modal = bot.Modal()")
    project.load = AsyncMock(return_value=project._package)
    scope = {"__name__": "guard_test_extension"}
    wrapper = build(license_key=KEY, server_url=URL, project_slug=SLUG, kind="extension", embed=False)
    exec(compile(wrapper, "<guard-test-extension>", "exec"), scope)
    scope["project"] = project
    bot = Bot()
    bot.Modal = discord.Modal
    try:
        await scope["setup"](bot)
        await bot.modal._scheduled_task(SimpleNamespace(client=bot))
        assert bot.modal.runs == 0
    finally:
        await scope["teardown"](bot)
