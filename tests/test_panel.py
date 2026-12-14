import asyncio

from relay import __version__
from relay.ledger import Ledger
from relay.panel import PanelApi
from relay.policy import ProfileRotations, ProviderCatalog
from relay.router import Router
from relay.state import StateStore


class FakeProvider:
    def __init__(self, pid, model):
        self.provider_config = {"id": pid, "modalities": ["text"], "max_context_tokens": 0}
        self._meta = type("M", (), {"id": pid, "model": model, "type": "openai", "provider_type": "chat_completion"})()

    def meta(self):
        return self._meta


def profile_config(main, fallbacks):
    return {"agent": {"runtime": "astrbot", "config": {"model": {"provider_id": main, "fallback_provider_ids": list(fallbacks)}}}}


class FakeMgr:
    def __init__(self, profiles):
        self._profiles = profiles
        self.confs = {pid: cfg for pid, (_n, cfg) in profiles.items()}

    def get_conf_list(self):
        return [{"id": pid, "name": n, "path": ""} for pid, (n, _c) in self._profiles.items()]

    def get_conf_info(self, umo):
        return {"id": "p1", "name": self._profiles["p1"][0], "path": ""}

    def get_conf(self, umo):
        return self._profiles["p1"][1]


class FakeContext:
    def __init__(self, profiles):
        self.astrbot_config_mgr = FakeMgr(profiles)
        self.providers = {p.meta().id: p for p in [FakeProvider("a", "m1"), FakeProvider("b", "m2")]}

    def get_all_providers(self):
        return list(self.providers.values())

    def get_provider_by_id(self, pid):
        return self.providers.get(pid)

    def get_config(self, umo=None):
        return self.astrbot_config_mgr.get_conf(umo) if umo else {}


class FakePlugin:
    def __init__(self, tmp_path):
        self.plugin_name = "astrbot_plugin_astr_relay"
        self.enabled = True
        self.quota_guard = True
        self.sync_interval = 600.0
        self.config = {}
        profiles = {
            "p1": ("露娜", profile_config("a", ["b"])),
            "p2": ("茉心", profile_config("b", [])),
        }
        self.context = FakeContext(profiles)
        self.pool = ProviderCatalog()
        self.ledger = Ledger(tmp_path)
        self.ledger.begin()
        self.state = StateStore(tmp_path)
        self.rotations = ProfileRotations()
        self.router = Router(self)
        self.router.sync(force=True)


def test_routes_are_read_only(tmp_path):
    api = PanelApi(FakePlugin(tmp_path))
    assert api.routes()
    for sub, method in api.routes():
        assert method == "GET", sub


def test_panel_module_has_no_post_or_model_selection(tmp_path):
    src = open("relay/panel.py", encoding="utf-8").read()
    assert '"POST"' not in src
    assert "select_provider" not in src


def test_overview_payload_shape_with_profiles(tmp_path):
    plugin = FakePlugin(tmp_path)
    plugin.ledger.record_request("a", model="m1", bot="露娜#123", profile_id="p1", profile_name="露娜")
    api = PanelApi(plugin)
    payload = api.payload()
    assert payload["version"] == __version__
    assert "models" in payload and "totals" in payload and "events" in payload
    profiles = {p["profile_id"]: p for p in payload["profiles"]}
    assert set(profiles) == {"p1", "p2"}
    assert profiles["p1"]["name"] == "露娜"
    assert profiles["p1"]["requests"] == 1
    assert profiles["p1"]["current_provider_id"] == "a"
    roles = {m["role"] for m in profiles["p1"]["models"]}
    assert "主模型" in roles and "回退第一个" in roles
    assert profiles["p1"]["bots"][0]["bot"] == "露娜#123"
    assert profiles["p2"]["requests"] == 0
    conf = payload["config"]
    assert set(conf) == {
        "enable", "day_reset_hour", "quota_guard",
        "rotate_mode", "rotate_count", "rotate_tokens", "rotate_minutes", "rotate_days",
    }
    assert conf["rotate_mode"] == "count" and conf["rotate_count"] == 25


def test_handlers_return_payload(tmp_path):
    api = PanelApi(FakePlugin(tmp_path))
    result = asyncio.run(api.h_overview())
    assert isinstance(result, dict)
    assert result["version"] == __version__
    assert "profiles" in result
