import asyncio

from relay import __version__
from relay.panel import PanelApi
from relay.ledger import Ledger
from relay.policy import ModelPool
from relay.state import StateStore
from relay.router import Router


class FakePlugin:
    def __init__(self, tmp_path):
        self.plugin_name = "astrbot_plugin_astr_relay"
        self.enabled = True
        self.quota_guard = True
        self.sync_interval = 600.0
        self.pool = ModelPool()
        self.ledger = Ledger(tmp_path)
        self.ledger.begin()
        self.state = StateStore(tmp_path)
        self.router = Router(self)
        self.context = None


def test_routes_are_read_only(tmp_path):
    plugin = FakePlugin(tmp_path)
    api = PanelApi(plugin)
    routes = api.routes()
    assert routes
    for sub, method in routes:
        assert method == "GET", sub


def test_panel_module_has_no_post_or_model_selection(tmp_path):
    src = open("relay/panel.py", encoding="utf-8").read()
    assert '"POST"' not in src
    assert "select_provider" not in src


def test_overview_payload_shape(tmp_path):
    plugin = FakePlugin(tmp_path)
    api = PanelApi(plugin)
    payload = api.payload()
    assert payload["version"] == __version__
    assert "models" in payload and "totals" in payload and "events" in payload
    assert payload["config"]["enable"] is True
    assert set(payload["config"]) == {"enable", "day_reset_hour", "quota_guard"}


def test_handlers_return_payload(tmp_path):
    plugin = FakePlugin(tmp_path)
    api = PanelApi(plugin)
    result = asyncio.run(api.h_overview())
    assert isinstance(result, dict)
    assert result["version"] == __version__
