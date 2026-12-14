import time
from types import SimpleNamespace

from relay.ledger import Ledger
from relay.policy import ProfileRotations, ProviderCatalog
from relay.router import PICK_KEY, Router
from relay.state import StateStore


class FakeProvider:
    def __init__(self, pid, model):
        self.provider_config = {"id": pid, "modalities": ["text"], "max_context_tokens": 0}
        self._meta = SimpleNamespace(id=pid, model=model, type="openai", provider_type="chat_completion")

    def meta(self):
        return self._meta


def profile_config(main, fallbacks):
    return {
        "agent": {
            "runtime": "astrbot",
            "config": {"model": {"provider_id": main, "fallback_provider_ids": list(fallbacks)}},
        }
    }


class FakeConfigMgr:
    def __init__(self, profiles, routing):
        self._profiles = profiles
        self._routing = routing or {}
        self.confs = {pid: cfg for pid, (_name, cfg) in profiles.items()}

    def get_conf_list(self):
        return [{"id": pid, "name": name, "path": ""} for pid, (name, _cfg) in self._profiles.items()]

    def get_conf_info(self, umo):
        pid = self._routing.get(umo, "default")
        name = self._profiles.get(pid, (pid, {}))[0]
        return {"id": pid, "name": name, "path": ""}

    def get_conf(self, umo):
        pid = self._routing.get(umo, "default")
        return self._profiles[pid][1]


class FakeContext:
    def __init__(self, providers, profiles=None, routing=None):
        self.providers = {p.meta().id: p for p in providers}
        if profiles:
            self.astrbot_config_mgr = FakeConfigMgr(profiles, routing or {})

    def get_all_providers(self):
        return list(self.providers.values())

    def get_provider_by_id(self, pid):
        return self.providers.get(pid)

    def get_config(self, umo=None):
        mgr = getattr(self, "astrbot_config_mgr", None)
        if mgr is not None:
            return mgr.get_conf(umo or "")
        return {}


class FakeEvent:
    def __init__(self, text="hi", image=False, umo="露娜:group_message:1", self_id="12345", platform_id="露娜"):
        self.extras = {}
        self.text = text
        self.image = image
        self.self_id = self_id
        self.platform_id = platform_id
        self.unified_msg_origin = umo

    def set_extra(self, k, v):
        self.extras[k] = v

    def get_extra(self, k, default=None):
        return self.extras.get(k, default)

    def get_messages(self):
        segs = [type("Plain", (), {"text": self.text})()] if self.text else []
        if self.image:
            segs.append(type("Image", (), {})())
        return segs

    def get_message_type(self):
        return SimpleNamespace(value="group_message")

    def get_self_id(self):
        return self.self_id

    def get_platform_id(self):
        return self.platform_id


class FakePlugin:
    def __init__(self, tmp_path, providers, profiles=None, routing=None, config=None):
        if profiles is None:
            profiles = {"default": ("默认配置文件", profile_config("a", ["b"]))}
        self.context = FakeContext(providers, profiles, routing or {})
        self.pool = ProviderCatalog()
        self.ledger = Ledger(tmp_path)
        self.ledger.begin(now=time.time())
        self.state = StateStore(tmp_path)
        self.config = config if config is not None else {}
        self.rotations = ProfileRotations()
        self.enabled = True
        self.quota_guard = True
        self.sync_interval = 600.0
        self.router = Router(self)


def build(tmp_path, providers=None, profiles=None, routing=None, config=None):
    if providers is None:
        providers = [FakeProvider("a", "m1"), FakeProvider("b", "m2")]
    plugin = FakePlugin(tmp_path, providers, profiles, routing, config)
    return plugin, plugin.router


def _make_request(router, event):
    import asyncio

    asyncio.run(router.on_event(event))
    asyncio.run(router.on_llm_request(event, None))


def test_on_event_sets_selected_provider_from_profile(tmp_path):
    import asyncio

    _plugin, router = build(tmp_path)
    event = FakeEvent()
    asyncio.run(router.on_event(event))
    assert event.get_extra("selected_provider") == "a"
    meta = event.get_extra(PICK_KEY)
    assert isinstance(meta, dict) and meta["profile_id"] == "default"


def test_profiles_have_independent_pools(tmp_path):
    import asyncio

    profiles = {
        "p1": ("露娜", profile_config("a", ["b"])),
        "p2": ("茉心", profile_config("c", [])),
    }
    routing = {"露娜:group_message:1": "p1", "茉心:group_message:1": "p2"}
    _plugin, router = build(
        tmp_path,
        providers=[FakeProvider("a", "m1"), FakeProvider("b", "m2"), FakeProvider("c", "m3")],
        profiles=profiles,
        routing=routing,
    )
    e1 = FakeEvent(umo="露娜:group_message:1", platform_id="露娜")
    e2 = FakeEvent(umo="茉心:group_message:1", platform_id="茉心")
    asyncio.run(router.on_event(e1))
    asyncio.run(router.on_event(e2))
    assert e1.get_extra("selected_provider") == "a"
    assert e2.get_extra("selected_provider") == "c"


def test_count_mode_switches_at_25_and_first_fallback_only(tmp_path):
    import asyncio

    profiles = {"default": ("默认配置文件", profile_config("a", ["b", "c"]))}
    plugin, router = build(
        tmp_path,
        providers=[FakeProvider("a", "m1"), FakeProvider("b", "m2"), FakeProvider("c", "m3")],
        profiles=profiles,
        config={"rotate_mode": "count", "rotate_count": 25},
    )
    picked = []
    for _ in range(26):
        event = FakeEvent()
        asyncio.run(router.on_event(event))
        asyncio.run(router.on_llm_request(event, None))
        picked.append(event.get_extra("selected_provider"))
    assert picked[:25] == ["a"] * 25
    assert picked[25] == "b"
    for _ in range(25):
        event = FakeEvent()
        asyncio.run(router.on_event(event))
        asyncio.run(router.on_llm_request(event, None))
        last = event.get_extra("selected_provider")
    assert last == "a"


def test_request_counted_once_and_recorded_with_profile_and_bot(tmp_path):
    import asyncio

    plugin, router = build(tmp_path)
    event = FakeEvent()
    _make_request(router, event)
    asyncio.run(router.on_llm_request(event, None))
    snap = plugin.ledger.snapshot()
    assert snap["total_requests"] == 1
    profiles = {p["profile_id"]: p for p in snap["profiles"]}
    assert profiles["default"]["name"] == "默认配置文件"
    assert profiles["default"]["requests"] == 1
    assert "露娜" in profiles["default"]["bots"]


def test_usage_attributed_to_chosen_model_and_profile(tmp_path):
    import asyncio

    plugin, router = build(tmp_path)
    event = FakeEvent()
    _make_request(router, event)
    resp = SimpleNamespace(role="assistant", usage=SimpleNamespace(input_other=10, input_cached=5, output=7))
    asyncio.run(router.on_llm_response(event, resp))
    snap = plugin.ledger.snapshot()
    row = [m for m in snap["models"] if m["provider_id"] == "a"][0]
    assert row["requests"] == 1 and row["measured_tokens"] == 22
    prof = [p for p in snap["profiles"] if p["profile_id"] == "default"][0]
    assert prof["measured_tokens"] == 22


def test_estimate_when_usage_missing(tmp_path):
    import asyncio

    plugin, router = build(tmp_path, providers=[FakeProvider("a", "m1")], profiles={"default": ("默认配置文件", profile_config("a", []))})
    event = FakeEvent(text="abcdefghi")
    _make_request(router, event)
    asyncio.run(router.on_llm_response(event, SimpleNamespace(role="assistant", usage=None)))
    snap = plugin.ledger.snapshot()
    row = [m for m in snap["models"] if m["provider_id"] == "a"][0]
    assert row["est_tokens"] == 3 and row["measured_tokens"] == 0


def test_missing_main_falls_back_to_available_pool_model(tmp_path):
    import asyncio

    _plugin, router = build(tmp_path, providers=[FakeProvider("b", "m2")], profiles={"default": ("默认配置文件", profile_config("a", ["b"]))})
    event = FakeEvent()
    asyncio.run(router.on_event(event))
    assert event.get_extra("selected_provider") == "b"


def test_no_available_provider_sets_no_extra(tmp_path):
    import asyncio

    _plugin, router = build(tmp_path, providers=[], profiles={"default": ("默认配置文件", profile_config("a", []))})
    event = FakeEvent()
    asyncio.run(router.on_event(event))
    assert event.get_extra("selected_provider") is None


def test_error_response_records_failure_and_cooldown(tmp_path):
    import asyncio

    plugin, router = build(tmp_path)
    event = FakeEvent()
    _make_request(router, event)
    picked = event.get_extra("selected_provider")
    resp = SimpleNamespace(role="err", completion_text="429 too many requests", usage=None)
    asyncio.run(router.on_llm_response(event, resp))
    snap = plugin.ledger.snapshot()
    row = [m for m in snap["models"] if m["provider_id"] == picked][0]
    assert row["failures"] == 1
    assert plugin.pool.slots[picked].cooldown_until > 0
    nxt = FakeEvent()
    asyncio.run(router.on_event(nxt))
    assert nxt.get_extra("selected_provider") == "b"


def test_profile_config_change_is_followed_next_request(tmp_path):
    import asyncio

    profiles = {"default": ("默认配置文件", profile_config("a", ["b"]))}
    _plugin, router = build(
        tmp_path,
        providers=[FakeProvider("a", "m1"), FakeProvider("b", "m2"), FakeProvider("c", "m3"), FakeProvider("d", "m4")],
        profiles=profiles,
    )
    e1 = FakeEvent()
    asyncio.run(router.on_event(e1))
    assert e1.get_extra("selected_provider") == "a"
    # 用户在宿主里改了主模型和回退模型
    router.plugin.context.astrbot_config_mgr._profiles["default"] = ("默认配置文件", profile_config("c", ["d"]))
    router.plugin.context.astrbot_config_mgr.confs["default"] = profile_config("c", ["d"])
    e2 = FakeEvent()
    asyncio.run(router.on_event(e2))
    assert e2.get_extra("selected_provider") == "c"


def test_bot_key_uses_platform_id_only(tmp_path):
    from relay.router import bot_of

    assert bot_of(FakeEvent()) == "露娜"


def test_agent_done_error_records_failure_once_and_skips_estimate(tmp_path):
    import asyncio

    plugin, router = build(tmp_path)
    event = FakeEvent()
    _make_request(router, event)
    picked = event.get_extra("selected_provider")
    resp = SimpleNamespace(role="err", completion_text="429 too many requests", usage=None)
    asyncio.run(router.on_agent_done(event, None, resp))
    asyncio.run(router.on_llm_response(event, resp))
    snap = plugin.ledger.snapshot()
    row = [m for m in snap["models"] if m["provider_id"] == picked][0]
    assert row["failures"] == 1
    assert row["est_tokens"] == 0
    assert plugin.pool.slots[picked].cooldown_until > 0


def test_duplicate_llm_response_is_ignored(tmp_path):
    import asyncio

    plugin, router = build(tmp_path)
    event = FakeEvent()
    _make_request(router, event)
    resp = SimpleNamespace(role="assistant", usage=SimpleNamespace(input_other=10, input_cached=5, output=7))
    asyncio.run(router.on_llm_response(event, resp))
    asyncio.run(router.on_llm_response(event, resp))
    snap = plugin.ledger.snapshot()
    row = [m for m in snap["models"] if m["provider_id"] == "a"][0]
    assert row["requests"] == 1 and row["measured_tokens"] == 22


def test_agent_done_ignores_normal_response(tmp_path):
    import asyncio

    plugin, router = build(tmp_path)
    event = FakeEvent()
    _make_request(router, event)
    resp = SimpleNamespace(role="assistant", usage=SimpleNamespace(input_other=10, input_cached=5, output=7))
    asyncio.run(router.on_agent_done(event, None, resp))
    snap = plugin.ledger.snapshot()
    row = [m for m in snap["models"] if m["provider_id"] == "a"][0]
    assert row["measured_tokens"] == 0 and row["est_tokens"] == 0
