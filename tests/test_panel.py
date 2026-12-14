import asyncio
import csv
import io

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


def _seed_ledger(plugin):
    plugin.ledger.record_request("a", model="m1", bot="露娜#123", profile_id="p1", profile_name="露娜")
    plugin.ledger.record_usage(
        "a", input_other=100, input_cached=5, output=50, model="m1",
        bot="露娜#123", profile_id="p1", profile_name="露娜",
    )
    plugin.ledger.record_request("b", model="m2", bot="露娜#123", profile_id="p1", profile_name="露娜")
    plugin.ledger.record_estimate(
        "b", chars=90, model="m2", bot="露娜#123", profile_id="p1", profile_name="露娜",
    )
    plugin.ledger.record_failure(
        "b", model="m2", bot="露娜#123", profile_id="p1", profile_name="露娜",
    )


def test_csv_bytes_has_bom_and_expected_columns(tmp_path):
    api = PanelApi(FakePlugin(tmp_path))
    data = api.csv_bytes()
    assert data.startswith(b"\xef\xbb\xbf")
    text = data.decode("utf-8-sig")
    header = text.splitlines()[0].split(",")
    assert header[:6] == ["记录类型", "日期", "配置文件ID", "配置文件名称", "Bot", "模型名称"]
    for col in ("调用次数", "精确Token合计", "估算Token", "失败次数", "冷却剩余秒"):
        assert col in header


def test_csv_covers_all_profiles_models_bots_and_totals(tmp_path):
    plugin = FakePlugin(tmp_path)
    _seed_ledger(plugin)
    api = PanelApi(plugin)
    rows = list(csv.DictReader(io.StringIO(api.csv_bytes().decode("utf-8-sig"))))

    kinds = [r["记录类型"] for r in rows]
    assert kinds.count("全局汇总") == 1
    assert kinds.count("配置文件汇总") == 2  # p1 有消耗，p2 零消耗也列出
    assert "配置文件模型" in kinds and "配置文件Bot模型" in kinds and "全局模型" in kinds

    total = rows[0]
    assert total["记录类型"] == "全局汇总"
    assert total["调用次数"] == "2"
    assert total["输入未缓存Token"] == "100"
    assert total["输入缓存Token"] == "5"
    assert total["输出Token"] == "50"
    assert total["精确Token合计"] == "155"
    assert total["估算Token"] == "30"
    assert total["失败次数"] == "1"

    profs = {r["配置文件ID"]: r for r in rows if r["记录类型"] == "配置文件汇总"}
    assert set(profs) == {"p1", "p2"}
    p1 = profs["p1"]
    assert p1["调用次数"] == "2"
    assert p1["精确Token合计"] == "155"
    assert p1["估算Token"] == "30"
    assert p1["失败次数"] == "1"
    assert profs["p2"]["调用次数"] == "0" and profs["p2"]["精确Token合计"] == "0"

    p1_models = {r["Provider ID"]: r for r in rows if r["记录类型"] == "配置文件模型" and r["配置文件ID"] == "p1"}
    assert set(p1_models) == {"a", "b"}
    assert p1_models["a"]["角色"] == "主模型"
    assert p1_models["a"]["模型名称"] == "m1"
    assert p1_models["a"]["调用次数"] == "1"
    assert p1_models["a"]["精确Token合计"] == "155"
    assert p1_models["a"]["是否在池中"] == "是"
    assert p1_models["a"]["是否当前接力"] == "是"
    assert p1_models["b"]["角色"] == "回退第一个"
    assert p1_models["b"]["估算Token"] == "30"
    assert p1_models["b"]["失败次数"] == "1"

    bot_rows = [r for r in rows if r["记录类型"] == "配置文件Bot模型"]
    assert any(
        r["Bot"] == "露娜#123" and r["Provider ID"] == "a" and r["精确Token合计"] == "155"
        for r in bot_rows
    )

    global_models = {r["Provider ID"]: r for r in rows if r["记录类型"] == "全局模型"}
    assert {"a", "b"} <= set(global_models)
    assert global_models["a"]["精确Token合计"] == "155"
    assert global_models["b"]["估算Token"] == "30"
    assert global_models["b"]["失败次数"] == "1"


async def _response_body(resp):
    if hasattr(resp, "body_iterator"):
        chunks = []
        async for chunk in resp.body_iterator:
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8")
            chunks.append(bytes(chunk))
        return b"".join(chunks)
    body = getattr(resp, "body", None)
    if isinstance(body, (bytes, bytearray)):
        return bytes(body)
    if hasattr(resp, "text"):
        return resp.text.encode("utf-8")
    raise AssertionError("unexpected response type: " + type(resp).__name__)


def test_export_handler_returns_csv_attachment(tmp_path):
    plugin = FakePlugin(tmp_path)
    _seed_ledger(plugin)
    api = PanelApi(plugin)
    resp = asyncio.run(api.h_export())
    headers = {str(k).lower(): str(v) for k, v in resp.headers.items()}
    assert "text/csv" in headers.get("content-type", "")
    disposition = headers.get("content-disposition", "")
    assert disposition.startswith("attachment;")
    assert disposition.endswith('.csv"')
    body = asyncio.run(_response_body(resp))
    assert body.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"))))
    assert rows[0]["记录类型"] == "全局汇总"
    assert any(r["记录类型"] == "配置文件汇总" and r["配置文件ID"] == "p2" for r in rows)


def test_csv_cell_neutralizes_formula_and_handles_quotes(tmp_path):
    from relay.panel import _cell

    assert _cell("=1+1") == "'=1+1"
    assert _cell("+cmd") == "'+cmd"
    assert _cell("-3") == "'-3"
    assert _cell("@SUM") == "'@SUM"
    assert _cell("正常") == "正常"

    plugin = FakePlugin(tmp_path)
    plugin.ledger.record_request("a", model="m1", profile_id="weird", profile_name='=evil,"quote"')
    api = PanelApi(plugin)
    rows = list(csv.DictReader(io.StringIO(api.csv_bytes().decode("utf-8-sig"))))
    weird = [r for r in rows if r["记录类型"] == "配置文件汇总" and r["配置文件ID"] == "weird"][0]
    assert weird["配置文件名称"] == "\'=evil,\"quote\""


def test_csv_filename_uses_day(tmp_path):
    plugin = FakePlugin(tmp_path)
    payload = plugin.panel_placeholder = None
    api = PanelApi(plugin)
    name = api.csv_filename({"day": "2026-12-14"})
    assert name == "astr-relay-2026-12-14.csv"
    assert api.csv_filename({"day": ""}) == "astr-relay-today.csv"
