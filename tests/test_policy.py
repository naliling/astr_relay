import time
from types import SimpleNamespace

from relay.policy import (
    ProviderCatalog,
    ProfileRotations,
    describe_provider,
    pool_ids,
    read_profile_models,
    rotation_settings,
    is_deepseek_peak,
    is_deepseek_provider,
)


class FakeProvider:
    def __init__(self, pid, model, ptype="chat_completion", modalities=None, max_ctx=0):
        self.provider_config = {
            "id": pid,
            "modalities": modalities if modalities is not None else ["text"],
            "max_context_tokens": max_ctx,
        }
        self._meta = SimpleNamespace(id=pid, model=model, type="openai", provider_type=ptype)

    def meta(self):
        return self._meta

    def get_model(self):
        return self._meta.model


def _ts(y, mo, d, h=0, mi=0, s=0):
    return time.mktime((y, mo, d, h, mi, s, 0, 0, -1))


def _catalog(*providers):
    cat = ProviderCatalog()
    cat.sync(providers or [FakeProvider("a", "mA"), FakeProvider("b", "mB")])
    return cat


def _settings(mode="count", **kw):
    cfg = {"rotate_mode": mode}
    cfg.update(kw)
    return rotation_settings(cfg)


def test_describe_ignores_non_chat():
    assert describe_provider(FakeProvider("e", "embed", ptype="embedding")) is None
    info = describe_provider(FakeProvider("a", "m"))
    assert info["provider_id"] == "a" and info["model"] == "m"


def test_read_profile_models_supports_430_429_legacy():
    modern = {"agent": {"runtime": "astrbot", "config": {"model": {"provider_id": "p1", "fallback_provider_ids": ["p2", "p3"]}}}}
    assert read_profile_models(modern) == ("p1", ["p2", "p3"])
    legacy429 = {"agent_runner": {"config": {"model": {"provider_id": "p1", "fallback_provider_ids": ["p2"]}}}}
    assert read_profile_models(legacy429) == ("p1", ["p2"])
    old = {"provider_settings": {"default_provider_id": "p1", "fallback_chat_models": ["p2", "p3"]}}
    assert read_profile_models(old) == ("p1", ["p2", "p3"])
    assert read_profile_models(None) == ("", [])


def test_pool_ids_main_and_first_fallback_only():
    assert pool_ids("a", ["b", "c"]) == ["a", "b"]
    assert pool_ids("a", []) == ["a"]
    assert pool_ids("a", ["a", "b"]) == ["a"]
    assert pool_ids("", ["b"], default_id="d") == ["d", "b"]
    assert pool_ids("", [], default_id="d") == ["d"]


def test_default_settings_count_25():
    s = rotation_settings({})
    assert s["mode"] == "count" and s["count"] == 25
    assert s["tokens"] == 1000000 and s["minutes"] == 360 and s["days"] == 1


def test_catalog_ignores_non_chat_and_keeps_order():
    cat = ProviderCatalog()
    result = cat.sync([FakeProvider("a", "m1"), FakeProvider("e", "embed", ptype="embedding"), FakeProvider("b", "m2")])
    assert result["order"] == ["a", "b"]
    assert result["added"] == ["a", "b"]


def test_image_and_context_filters_inside_pool():
    cat = _catalog(
        FakeProvider("a", "m1", modalities=["text"], max_ctx=100),
        FakeProvider("b", "m2", modalities=["text", "image"], max_ctx=10000),
    )
    rot = ProfileRotations()
    rot.sync_profile("p", name="P", main="a", fallbacks=["b"])
    settings = _settings()
    now = _ts(2026, 12, 14, 10)
    day_key = "2026-12-14"
    pick = rot.pick("p", catalog=cat, settings=settings, now=now, day_key=day_key, day_start=now, need_image=True)
    assert pick.provider_id == "b"
    pick = rot.pick("p", catalog=cat, settings=settings, now=now, day_key=day_key, day_start=now, context_chars=500)
    assert pick.provider_id == "b"


def test_count_mode_switches_every_25_and_back_to_main():
    cat = _catalog()
    rot = ProfileRotations()
    rot.sync_profile("p", name="P", main="a", fallbacks=["b"])
    settings = _settings("count", rotate_count=25)
    now = _ts(2026, 12, 14, 10)
    seq = []
    for i in range(70):
        pick = rot.pick("p", catalog=cat, settings=settings, now=now + i, day_key="2026-12-14", day_start=now)
        seq.append(pick.provider_id)
        rot.record_request("p", pick.provider_id, settings=settings, day_key="2026-12-14", now=now + i)
    assert seq[:25] == ["a"] * 25
    assert seq[25:50] == ["b"] * 25
    assert seq[50:70] == ["a"] * 20


def test_count_mode_daily_reset_back_to_main():
    cat = _catalog()
    rot = ProfileRotations()
    rot.sync_profile("p", name="P", main="a", fallbacks=["b"])
    settings = _settings("count", rotate_count=2)
    t1 = _ts(2026, 12, 14, 23)
    for i in range(2):
        rot.record_request("p", "a", settings=settings, day_key="2026-12-14", now=t1 + i)
    tbl = rot.pick("p", catalog=cat, settings=settings, now=t1 + 5, day_key="2026-12-14", day_start=t1)
    assert tbl.provider_id == "b"
    t2 = _ts(2026, 12, 15, 0, 1)
    after = rot.pick("p", catalog=cat, settings=settings, now=t2, day_key="2026-12-15", day_start=t2)
    assert after.provider_id == "a"


def test_tokens_mode_switches_by_threshold():
    cat = _catalog()
    rot = ProfileRotations()
    rot.sync_profile("p", name="P", main="a", fallbacks=["b"])
    settings = _settings("tokens", rotate_tokens=100)
    now = _ts(2026, 12, 14, 10)
    day_start = _ts(2026, 12, 14, 0)
    rot.record_tokens("p", "a", 60, settings=settings, day_key="2026-12-14", now=now)
    assert rot.pick("p", catalog=cat, settings=settings, now=now, day_key="2026-12-14", day_start=day_start).provider_id == "a"
    rot.record_tokens("p", "a", 50, settings=settings, day_key="2026-12-14", now=now)
    assert rot.pick("p", catalog=cat, settings=settings, now=now, day_key="2026-12-14", day_start=day_start).provider_id == "b"


def test_time_mode_switches_every_interval_from_day_start():
    cat = _catalog()
    rot = ProfileRotations()
    rot.sync_profile("p", name="P", main="a", fallbacks=["b"])
    settings = _settings("time", rotate_minutes=60)
    day_start = _ts(2026, 12, 14, 0)
    day_key = "2026-12-14"
    assert rot.pick("p", catalog=cat, settings=settings, now=day_start + 3599, day_key=day_key, day_start=day_start).provider_id == "a"
    assert rot.pick("p", catalog=cat, settings=settings, now=day_start + 3600, day_key=day_key, day_start=day_start).provider_id == "b"
    assert rot.pick("p", catalog=cat, settings=settings, now=day_start + 7200, day_key=day_key, day_start=day_start).provider_id == "a"


def test_day_mode_switches_by_day():
    cat = _catalog()
    rot = ProfileRotations()
    rot.sync_profile("p", name="P", main="a", fallbacks=["b"])
    settings = _settings("day", rotate_days=1)
    t0 = _ts(2026, 12, 14, 10)
    assert rot.pick("p", catalog=cat, settings=settings, now=t0, day_key="2026-12-14", day_start=t0).provider_id == "a"
    t1 = _ts(2026, 12, 15, 10)
    assert rot.pick("p", catalog=cat, settings=settings, now=t1, day_key="2026-12-15", day_start=t1).provider_id == "b"
    t2 = _ts(2026, 12, 16, 10)
    assert rot.pick("p", catalog=cat, settings=settings, now=t2, day_key="2026-12-16", day_start=t2).provider_id == "a"


def test_cooldown_temporarily_uses_other_then_returns():
    cat = _catalog()
    rot = ProfileRotations()
    rot.sync_profile("p", name="P", main="a", fallbacks=["b"])
    settings = _settings()
    now = _ts(2026, 12, 14, 10)
    slot = cat.record_failure("a", reason="HTTP 429 rate limit", now=now)
    assert slot.cooldown_until > now
    pick = rot.pick("p", catalog=cat, settings=settings, now=now + 0.5, day_key="2026-12-14", day_start=now)
    assert pick.provider_id == "b" and pick.temporary is True
    later = now + 61.0
    assert rot.pick("p", catalog=cat, settings=settings, now=later, day_key="2026-12-14", day_start=now).provider_id == "a"


def test_failure_guard_off_does_not_cool_immediately():
    cat = _catalog()
    now = 1000.0
    slot = cat.record_failure("a", reason="429", now=now, quota_guard=False)
    assert slot.cooldown_until == 0.0
    assert cat.record_success("a", now=now) is None


def test_single_model_without_fallback_always_picked():
    cat = _catalog()
    rot = ProfileRotations()
    rot.sync_profile("p", name="P", main="a", fallbacks=[])
    settings = _settings("count", rotate_count=1)
    now = _ts(2026, 12, 14, 10)
    for i in range(5):
        pick = rot.pick("p", catalog=cat, settings=settings, now=now + i, day_key="2026-12-14", day_start=now)
        assert pick.provider_id == "a"
        rot.record_request("p", "a", settings=settings, day_key="2026-12-14", now=now + i)


def test_rotation_state_roundtrip():
    rot = ProfileRotations()
    rot.sync_profile("p", name="P", main="a", fallbacks=["b"])
    rot.record_request("p", "a", settings=_settings("count", rotate_count=1), day_key="2026-12-14", now=1.0)
    dumped = rot.dump()
    other = ProfileRotations()
    other.load(dumped)
    assert other.get("p")["index"] == 1
    assert other.get("p")["pool"] == ["a", "b"]


def test_deepseek_provider_detection():
    assert is_deepseek_provider("deepseek-offro/deepseek-flash")
    assert is_deepseek_provider("x", "DeepSeek-V4-Pro")
    assert not is_deepseek_provider("gemini/gemini-flash", "gemini")


def test_deepseek_peak_matches_official_utc_windows():
    # 北京时间 2026-12-14 是周一；本地 _ts 生成的是北京时间
    assert is_deepseek_peak(_ts(2026, 12, 14, 10))   # 北京 10 点 = UTC 02，峰
    assert is_deepseek_peak(_ts(2026, 12, 14, 15))   # 北京 15 点 = UTC 07，峰
    assert not is_deepseek_peak(_ts(2026, 12, 14, 13))  # 北京 13 点 = UTC 05，谷
    assert not is_deepseek_peak(_ts(2026, 12, 14, 20))  # 北京 20 点 = UTC 12，谷
    assert not is_deepseek_peak(_ts(2026, 12, 19, 10))  # 周六全天谷


def _deepseek_catalog():
    return ProviderCatalog()


def test_deepseek_mode_peak_uses_backup_valley_uses_deepseek():
    cat = _catalog(
        FakeProvider("deepseek-offro/deepseek-flash", "flash"),
        FakeProvider("gemini/gemini-flash", "gem"),
    )
    rot = ProfileRotations()
    rot.sync_profile("p", name="P", main="deepseek-offro/deepseek-flash", fallbacks=["gemini/gemini-flash"])
    settings = _settings("deepseek")
    peak = rot.pick("p", catalog=cat, settings=settings, now=_ts(2026, 12, 14, 10), day_key="2026-12-14", day_start=0)
    assert peak.provider_id == "gemini/gemini-flash"
    valley = rot.pick("p", catalog=cat, settings=settings, now=_ts(2026, 12, 14, 13), day_key="2026-12-14", day_start=0)
    assert valley.provider_id == "deepseek-offro/deepseek-flash"
    weekend = rot.pick("p", catalog=cat, settings=settings, now=_ts(2026, 12, 19, 10), day_key="2026-12-19", day_start=0)
    assert weekend.provider_id == "deepseek-offro/deepseek-flash"


def test_deepseek_mode_works_when_deepseek_is_backup():
    cat = _catalog(
        FakeProvider("gemini/gemini-flash", "gem"),
        FakeProvider("deepseek-offro/deepseek-flash", "flash"),
    )
    rot = ProfileRotations()
    rot.sync_profile("p", name="P", main="gemini/gemini-flash", fallbacks=["deepseek-offro/deepseek-flash"])
    settings = _settings("deepseek")
    peak = rot.pick("p", catalog=cat, settings=settings, now=_ts(2026, 12, 14, 10), day_key="2026-12-14", day_start=0)
    assert peak.provider_id == "gemini/gemini-flash"
    valley = rot.pick("p", catalog=cat, settings=settings, now=_ts(2026, 12, 14, 13), day_key="2026-12-14", day_start=0)
    assert valley.provider_id == "deepseek-offro/deepseek-flash"


def test_deepseek_mode_without_deepseek_stays_on_main():
    cat = _catalog()
    rot = ProfileRotations()
    rot.sync_profile("p", name="P", main="a", fallbacks=["b"])
    settings = _settings("deepseek")
    assert rot.pick("p", catalog=cat, settings=settings, now=_ts(2026, 12, 14, 10), day_key="2026-12-14", day_start=0).provider_id == "a"
    assert rot.pick("p", catalog=cat, settings=settings, now=_ts(2026, 12, 14, 13), day_key="2026-12-14", day_start=0).provider_id == "a"
