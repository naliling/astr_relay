import time

from relay.ledger import Ledger


def _ts(y, mo, d, h, mi=0):
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


def test_day_key_respects_reset_hour(tmp_path):
    led = Ledger(tmp_path, reset_hour=4, clock=lambda: _ts(2026, 12, 14, 3, 0))
    assert led.day_key() == "2026-12-13"
    assert led.day_key(_ts(2026, 12, 14, 5, 0)) == "2026-12-14"


def test_record_and_snapshot_by_model(tmp_path):
    led = Ledger(tmp_path, reset_hour=0)
    led.begin(now=_ts(2026, 12, 14, 10, 0))
    led.record_request("a", model="m1", bot="bot1", now=_ts(2026, 12, 14, 10, 0))
    led.record_request("a", model="m1", bot="bot1", now=_ts(2026, 12, 14, 10, 1))
    led.record_usage("a", input_other=10, input_cached=5, output=7, model="m1", bot="bot1", now=_ts(2026, 12, 14, 10, 1))
    led.record_estimate("b", chars=90, model="m2", now=_ts(2026, 12, 14, 10, 1))
    led.record_failure("b", model="m2", now=_ts(2026, 12, 14, 10, 1))
    snap = led.snapshot(now=_ts(2026, 12, 14, 10, 2))
    models = {m["provider_id"]: m for m in snap["models"]}
    assert models["a"]["requests"] == 2
    assert models["a"]["measured_tokens"] == 22
    assert models["b"]["est_tokens"] == 30 and models["b"]["failures"] == 1
    assert snap["total_tokens"] == 22 and snap["total_est_tokens"] == 30
    bot = snap["bots"]["bot1"]["models"]["a"]
    assert bot["requests"] == 2 and bot["in_other"] == 10


def test_record_profile_dimension(tmp_path):
    now = _ts(2026, 12, 14, 10, 0)
    led = Ledger(tmp_path, reset_hour=0)
    led.begin(now=now)
    led.record_request("a", model="m1", bot="露娜#111", profile_id="p1", profile_name="露娜", now=now)
    led.record_request("b", model="m2", bot="露娜#111", profile_id="p1", profile_name="露娜", now=now)
    led.record_usage("a", input_other=100, output=50, model="m1", bot="露娜#111", profile_id="p1", profile_name="露娜", now=now)
    led.record_request("a", model="m1", bot="茉心#222", profile_id="p2", profile_name="茉心", now=now)
    snap = led.snapshot(now=now)
    profiles = {p["profile_id"]: p for p in snap["profiles"]}
    assert set(profiles) == {"p1", "p2"}
    assert profiles["p1"]["name"] == "露娜" and profiles["p1"]["requests"] == 2
    assert profiles["p1"]["measured_tokens"] == 150
    p1models = {m["provider_id"]: m for m in profiles["p1"]["models"]}
    assert p1models["a"]["requests"] == 1 and p1models["b"]["requests"] == 1
    bot_a = profiles["p1"]["bots"]["露娜#111"]["models"]["a"]
    assert bot_a["in_other"] == 100 and bot_a["out"] == 50
    assert profiles["p2"]["requests"] == 1


def test_persisted_to_disk_and_reloaded(tmp_path):
    now = _ts(2026, 12, 14, 12, 0)
    led = Ledger(tmp_path, reset_hour=0)
    led.begin(now=now)
    led.record_request("a", model="m1", profile_id="p1", profile_name="P1", now=now)
    led2 = Ledger(tmp_path, reset_hour=0)
    led2.begin(now=now)
    snap = led2.snapshot(now=now)
    assert snap["total_requests"] == 1
    assert snap["profiles"][0]["profile_id"] == "p1"
    assert (tmp_path / "ledger" / "2026-12-14.json").exists()


def test_backfill_skips_rows_after_start_and_maps_profile(tmp_path):
    now = _ts(2026, 12, 14, 12, 0)
    led = Ledger(tmp_path, reset_hour=0)
    led.begin(now=now)
    merged = led.backfill(
        [
            {"provider_id": "a", "model": "m1", "in_other": 5, "out": 3, "created_at": now - 100, "status": "completed", "profile_id": "p1", "profile_name": "P1", "bot": "露娜#1"},
            {"provider_id": "a", "model": "m1", "in_other": 50, "out": 30, "created_at": now + 1, "status": "completed"},
            {"provider_id": "b", "model": "m2", "in_other": 1, "created_at": now - 50, "status": "aborted"},
        ],
        now=now,
    )
    assert merged == 2
    snap = led.snapshot(now=now)
    models = {m["provider_id"]: m for m in snap["models"]}
    assert models["a"]["requests"] == 1 and models["a"]["measured_tokens"] == 8
    assert models["b"]["failures"] == 1
    profiles = {p["profile_id"]: p for p in snap["profiles"]}
    assert profiles["p1"]["requests"] == 1 and profiles["p1"]["measured_tokens"] == 8


def test_legacy_ledger_without_profiles_still_works(tmp_path):
    import json

    day = "2026-12-14"
    path = tmp_path / "ledger" / (day + ".json")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"day": day, "models": {"a": {"model": "m1", "requests": 2, "in_other": 10, "in_cached": 0, "out": 5, "est_tokens": 0, "failures": 0}}, "bots": {}}), encoding="utf-8")
    led = Ledger(tmp_path, reset_hour=0)
    led.begin(now=_ts(2026, 12, 14, 10))
    snap = led.snapshot(now=_ts(2026, 12, 14, 10))
    assert snap["total_requests"] == 2 and snap["profiles"] == []


def test_backfill_is_idempotent_across_restart_with_watermark(tmp_path):
    day = _ts(2026, 12, 14, 12, 0)
    led = Ledger(tmp_path, reset_hour=0)
    led.begin(now=day)
    before = {
        "provider_id": "a", "model": "m1", "in_other": 5, "out": 3,
        "created_at": day - 100, "status": "completed",
        "profile_id": "p1", "profile_name": "P1", "bot": "露娜",
    }
    assert led.backfill([before], now=day) == 1
    led.record_request("a", model="m1", bot="露娜", profile_id="p1", profile_name="P1", now=day + 60)
    led.close(now=day + 120)
    led2 = Ledger(tmp_path, reset_hour=0)
    led2.begin(now=day + 300)
    rows = [
        before,
        {"provider_id": "a", "model": "m1", "in_other": 10, "out": 4, "created_at": day + 60, "status": "completed", "profile_id": "p1", "profile_name": "P1", "bot": "露娜"},
        {"provider_id": "a", "model": "m1", "in_other": 7, "out": 2, "created_at": day + 200, "status": "completed", "profile_id": "p1", "profile_name": "P1", "bot": "露娜"},
    ]
    assert led2.backfill(rows, now=day + 300) == 1
    snap = led2.snapshot(now=day + 300)
    assert snap["total_requests"] == 3
    row = [m for m in snap["models"] if m["provider_id"] == "a"][0]
    assert row["measured_tokens"] == 17
    # 同一水位下再次补账不应重复累计
    assert led2.backfill(rows, now=day + 301) == 0
    row2 = [m for m in led2.snapshot(now=day + 301)["models"] if m["provider_id"] == "a"][0]
    assert row2["measured_tokens"] == 17 and row2["requests"] == 3


def test_backfill_skips_legacy_day_without_watermark(tmp_path):
    import json
    day_key = "2026-12-14"
    path = tmp_path / "ledger" / (day_key + ".json")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "day": day_key,
        "models": {"a": {"model": "m1", "requests": 2, "in_other": 10, "in_cached": 0, "out": 5, "est_tokens": 0, "failures": 0}},
        "bots": {},
    }), encoding="utf-8")
    day = _ts(2026, 12, 14, 12, 0)
    led = Ledger(tmp_path, reset_hour=0)
    led.begin(now=day)
    row = {"provider_id": "a", "model": "m1", "in_other": 5, "out": 3, "created_at": day - 100, "status": "completed"}
    assert led.backfill([row], now=day) == 0
    assert led.snapshot(now=day)["total_requests"] == 2


def test_prune_removes_old_days(tmp_path):
    led = Ledger(tmp_path, reset_hour=0, keep_days=3)
    old = _ts(2026, 11, 1, 12, 0)
    led.begin(now=old)
    led.record_request("a", now=old)
    now = _ts(2026, 12, 14, 12, 0)
    led.begin(now=now)
    assert led.prune(now=now) >= 1
    assert not (tmp_path / "ledger" / "2026-11-01.json").exists()
