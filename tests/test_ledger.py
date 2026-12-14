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
    assert models["a"]["in_other"] == 10 and models["a"]["out"] == 7
    assert models["b"]["est_tokens"] == 30
    assert models["b"]["failures"] == 1
    assert snap["total_tokens"] == 22
    assert snap["total_est_tokens"] == 30
    bot = snap["bots"]["bot1"]["models"]["a"]
    assert bot["requests"] == 2 and bot["in_other"] == 10


def test_persisted_to_disk_and_reloaded(tmp_path):
    now = _ts(2026, 12, 14, 12, 0)
    led = Ledger(tmp_path, reset_hour=0)
    led.begin(now=now)
    led.record_request("a", model="m1", now=now)
    led2 = Ledger(tmp_path, reset_hour=0)
    led2.begin(now=now)
    snap = led2.snapshot(now=now)
    assert snap["total_requests"] == 1
    assert (tmp_path / "ledger" / "2026-12-14.json").exists()


def test_backfill_skips_rows_after_start(tmp_path):
    now = _ts(2026, 12, 14, 12, 0)
    led = Ledger(tmp_path, reset_hour=0)
    led.begin(now=now)
    merged = led.backfill(
        [
            {"provider_id": "a", "model": "m1", "in_other": 5, "out": 3, "created_at": now - 100, "status": "completed"},
            {"provider_id": "a", "model": "m1", "in_other": 50, "out": 30, "created_at": now + 1, "status": "completed"},
            {"provider_id": "b", "model": "m2", "in_other": 1, "created_at": now - 50, "status": "error"},
        ],
        now=now,
    )
    assert merged == 2
    snap = led.snapshot(now=now)
    models = {m["provider_id"]: m for m in snap["models"]}
    assert models["a"]["requests"] == 1
    assert models["a"]["measured_tokens"] == 8
    assert models["b"]["failures"] == 1


def test_prune_removes_old_days(tmp_path):
    led = Ledger(tmp_path, reset_hour=0, keep_days=3)
    old = _ts(2026, 11, 1, 12, 0)
    led.begin(now=old)
    led.record_request("a", now=old)
    now = _ts(2026, 12, 14, 12, 0)
    led.begin(now=now)
    removed = led.prune(now=now)
    assert removed >= 1
    assert not (tmp_path / "ledger" / "2026-11-01.json").exists()
