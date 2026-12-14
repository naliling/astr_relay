from types import SimpleNamespace

from relay.ledger import Ledger
from relay.policy import ModelPool
from relay.router import PICK_KEY, Router
from relay.state import StateStore


class FakeProvider:
    def __init__(self, pid, model):
        self.provider_config = {"id": pid, "modalities": ["text"], "max_context_tokens": 0}
        self._meta = SimpleNamespace(id=pid, model=model, type="openai", provider_type="chat_completion")

    def meta(self):
        return self._meta


class FakeContext:
    def __init__(self, providers):
        self.providers = {p.meta().id: p for p in providers}

    def get_all_providers(self):
        return list(self.providers.values())

    def get_provider_by_id(self, pid):
        return self.providers.get(pid)


class FakeEvent:
    def __init__(self, text="hi", image=False, group=True, self_id="bot1"):
        self.extras = {}
        self.text = text
        self.image = image
        self.group = group
        self.self_id = self_id

    def set_extra(self, k, v):
        self.extras[k] = v

    def get_extra(self, k, default=None):
        return self.extras.get(k, default)

    def get_messages(self):
        segs = [SimpleNamespace(text=self.text)] if self.text else []
        segs = [type("Plain", (), {"text": self.text})()] if self.text else []
        if self.image:
            segs.append(type("Image", (), {})())
        return segs

    def get_message_type(self):
        return SimpleNamespace(value="group_message" if self.group else "friend_message")

    def get_self_id(self):
        return self.self_id


class FakePlugin:
    def __init__(self, tmp_path, providers):
        self.context = FakeContext(providers)
        self.pool = ModelPool()
        self.ledger = Ledger(tmp_path)
        self.ledger.begin(now=time_now())
        self.state = StateStore(tmp_path)
        self.enabled = True
        self.quota_guard = True
        self.sync_interval = 600.0


def time_now():
    import time

    return time.time()


def build(tmp_path, providers):
    plugin = FakePlugin(tmp_path, providers)
    router = Router(plugin)
    return plugin, router


def test_on_event_sets_selected_provider(tmp_path):
    import asyncio

    plugin, router = build(tmp_path, [FakeProvider("a", "m1"), FakeProvider("b", "m2")])
    event = FakeEvent()
    asyncio.run(router.on_event(event))
    assert event.get_extra("selected_provider") in ("a", "b")
    assert isinstance(event.get_extra(PICK_KEY), dict)


def test_request_counted_once(tmp_path):
    import asyncio

    plugin, router = build(tmp_path, [FakeProvider("a", "m1"), FakeProvider("b", "m2")])
    event = FakeEvent()
    asyncio.run(router.on_event(event))
    asyncio.run(router.on_llm_request(event, None))
    asyncio.run(router.on_llm_request(event, None))
    snap = plugin.ledger.snapshot()
    assert snap["total_requests"] == 1


def test_usage_attributed_to_chosen_model(tmp_path):
    import asyncio

    plugin, router = build(tmp_path, [FakeProvider("a", "m1"), FakeProvider("b", "m2")])
    event = FakeEvent()
    asyncio.run(router.on_event(event))
    picked = event.get_extra("selected_provider")
    asyncio.run(router.on_llm_request(event, None))
    resp = SimpleNamespace(role="assistant", usage=SimpleNamespace(input_other=10, input_cached=5, output=7))
    asyncio.run(router.on_llm_response(event, resp))
    snap = plugin.ledger.snapshot()
    row = [m for m in snap["models"] if m["provider_id"] == picked][0]
    assert row["requests"] == 1
    assert row["measured_tokens"] == 22
    assert snap["total_tokens"] == 22


def test_estimate_when_usage_missing(tmp_path):
    import asyncio

    plugin, router = build(tmp_path, [FakeProvider("a", "m1")])
    event = FakeEvent(text="abcdefghi")
    asyncio.run(router.on_event(event))
    asyncio.run(router.on_llm_request(event, None))
    asyncio.run(router.on_llm_response(event, SimpleNamespace(role="assistant", usage=None)))
    snap = plugin.ledger.snapshot()
    row = [m for m in snap["models"] if m["provider_id"] == "a"][0]
    assert row["est_tokens"] == 3
    assert row["measured_tokens"] == 0


def test_stale_provider_falls_back_without_setting_extra(tmp_path):
    import asyncio

    plugin, router = build(tmp_path, [FakeProvider("a", "m1")])
    plugin.context.providers.clear()
    event = FakeEvent()
    asyncio.run(router.on_event(event))
    assert event.get_extra("selected_provider") is None


def test_error_response_records_failure_and_cooldown(tmp_path):
    import asyncio

    plugin, router = build(tmp_path, [FakeProvider("a", "m1"), FakeProvider("b", "m2")])
    event = FakeEvent()
    asyncio.run(router.on_event(event))
    picked = event.get_extra("selected_provider")
    asyncio.run(router.on_llm_request(event, None))
    resp = SimpleNamespace(role="err", completion_text="429 too many requests", usage=None)
    asyncio.run(router.on_llm_response(event, resp))
    snap = plugin.ledger.snapshot()
    row = [m for m in snap["models"] if m["provider_id"] == picked][0]
    assert row["failures"] == 1
    assert plugin.pool.slots[picked].cooldown_until > 0
