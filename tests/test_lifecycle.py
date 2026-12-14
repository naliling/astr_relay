import asyncio
import importlib.util
import logging
import sys
import types
from pathlib import Path

from relay.lifecycle import stop_task

ROOT = Path(__file__).resolve().parents[1]


def test_stop_task_swallows_cancelled_error():
    """回归：取消后台任务时 await 抛的是 CancelledError（BaseException），
    以前 except Exception 抓不到，会把卸载/重载请求一起取消成 500。"""

    async def scenario():
        async def sleeper():
            await asyncio.sleep(3600)

        task = asyncio.create_task(sleeper())
        await asyncio.sleep(0)
        await stop_task(task)
        assert task.cancelled()

    asyncio.run(scenario())


def test_stop_task_accepts_none():
    asyncio.run(stop_task(None))


def test_stop_task_handles_finished_task_and_child_exception():
    async def scenario():
        async def boom():
            raise RuntimeError("boom")

        task = asyncio.create_task(boom())
        await asyncio.sleep(0)
        await stop_task(task)

        async def quick():
            return 1

        done = asyncio.create_task(quick())
        await done
        await stop_task(done)

    asyncio.run(scenario())


def test_stop_task_tolerates_task_that_ignores_cancel():
    async def scenario():
        async def stubborn():
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                return "done"

        task = asyncio.create_task(stubborn())
        await asyncio.sleep(0)
        await stop_task(task)
        assert task.done() and not task.cancelled()

    asyncio.run(scenario())


def _install_astrbot_stubs():
    saved = {}
    names = ["astrbot", "astrbot.api", "astrbot.api.event", "astrbot.api.star"]
    for name in names:
        saved[name] = sys.modules.get(name)

    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = logging.getLogger("relay-test")
    event = types.ModuleType("astrbot.api.event")

    class AstrMessageEvent:
        pass

    class _Filter:
        class EventMessageType:
            ALL = "ALL"

        @staticmethod
        def event_message_type(*_a, **_k):
            return lambda f: f

        @staticmethod
        def on_llm_request(*_a, **_k):
            return lambda f: f

        @staticmethod
        def on_llm_response(*_a, **_k):
            return lambda f: f

        @staticmethod
        def on_agent_done(*_a, **_k):
            return lambda f: f

    event.AstrMessageEvent = AstrMessageEvent
    event.filter = _Filter()
    star = types.ModuleType("astrbot.api.star")

    class Context:
        pass

    class Star:
        def __init__(self, context=None, *_a, **_k):
            self.context = context

    star.Context = Context
    star.Star = Star
    astrbot.api = api
    sys.modules["astrbot"] = astrbot
    sys.modules["astrbot.api"] = api
    sys.modules["astrbot.api.event"] = event
    sys.modules["astrbot.api.star"] = star
    return saved


def test_plugin_terminate_does_not_raise_cancelled_error():
    """回归到真插件类：terminate() 取消巡检任务后必须干净返回，且 _task 归零。"""
    saved = _install_astrbot_stubs()
    pkg_name = "_relay_under_test"
    try:
        pkg = types.ModuleType(pkg_name)
        pkg.__path__ = [str(ROOT)]
        sys.modules[pkg_name] = pkg
        spec = importlib.util.spec_from_file_location(f"{pkg_name}.main", ROOT / "main.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)

        async def scenario():
            async def sleeper():
                await asyncio.sleep(3600)

            assert callable(getattr(mod.AstrRelayPlugin, "on_agent_done", None))
            plugin = object.__new__(mod.AstrRelayPlugin)
            task = asyncio.create_task(sleeper())
            await asyncio.sleep(0)
            plugin._task = task

            class DummyLedger:
                closed = False

                def close(self):
                    self.closed = True

            plugin.ledger = DummyLedger()
            await plugin.terminate()
            assert plugin._task is None
            assert task.cancelled()
            assert plugin.ledger.closed

        asyncio.run(scenario())
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old
        sys.modules.pop(f"{pkg_name}.main", None)
        sys.modules.pop(pkg_name, None)
