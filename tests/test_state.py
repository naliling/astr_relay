from relay.ledger import Ledger
from relay.policy import ModelPool
from relay.state import StateStore


class FakeProvider:
    def __init__(self, pid, model):
        self.provider_config = {"id": pid, "modalities": ["text"], "max_context_tokens": 0}
        self._meta = type("M", (), {"id": pid, "model": model, "type": "openai", "provider_type": "chat_completion"})()

    def meta(self):
        return self._meta


def test_add_remove_and_delta(tmp_path):
    pool = ModelPool()
    ledger = Ledger(tmp_path)
    ledger.begin(now=1700000000.0)
    store = StateStore(tmp_path)

    sync1 = pool.sync([FakeProvider("a", "m1"), FakeProvider("b", "m2")])
    out1 = store.apply_sync(sync1, pool.snapshot(), ledger.snapshot(now=1700000000.0), now=1700000000.0)
    assert out1["added"] == ["a", "b"]
    assert out1["counters"]["models_total"] == 2
    assert out1["counters"]["added"] == 2

    ledger.record_request("a", model="m1", now=1700000000.0)
    ledger.record_usage("a", input_other=10, output=5, model="m1", now=1700000000.0)

    sync2 = pool.sync([FakeProvider("a", "m1"), FakeProvider("b", "m2")])
    out2 = store.apply_sync(sync2, pool.snapshot(), ledger.snapshot(now=1700000000.0), now=1700000000.0)
    assert out2["deltas"]["a"]["requests"] == 1
    assert out2["deltas"]["a"]["measured_tokens"] == 15
    assert out2["added"] == [] and out2["removed"] == []

    sync3 = pool.sync([FakeProvider("a", "m1")])
    out3 = store.apply_sync(sync3, pool.snapshot(), ledger.snapshot(now=1700000000.0), now=1700000000.0)
    assert out3["removed"] == ["b"]
    changes = store.tail_changes(20)
    kinds = [c["kind"] for c in changes]
    assert "add" in kinds and "remove" in kinds
    removed = [c for c in changes if c["kind"] == "remove"][0]
    assert removed["provider_id"] == "b"
    assert store.data["counters"]["removed"] == 1
    assert store.data["counters"]["models_total"] == 1


def test_reorder_change_logged(tmp_path):
    pool = ModelPool()
    ledger = Ledger(tmp_path)
    ledger.begin(now=1700000000.0)
    store = StateStore(tmp_path)
    pool.sync([FakeProvider("a", "m1"), FakeProvider("b", "m2")])
    store.apply_sync(pool.sync([]) if False else {"added": ["a", "b"], "removed": [], "order_changed": False, "order": ["a", "b"]}, pool.snapshot(), ledger.snapshot(now=1700000000.0), now=1700000000.0)
    sync = pool.sync([FakeProvider("b", "m2"), FakeProvider("a", "m1")])
    out = store.apply_sync(sync, pool.snapshot(), ledger.snapshot(now=1700000000.0), now=1700000000.0)
    assert out["order_changed"] is True
    kinds = [c["kind"] for c in store.tail_changes(20)]
    assert "reorder" in kinds


def test_persistence_across_reload(tmp_path):
    store = StateStore(tmp_path)
    store.data["order"] = ["a"]
    store.data["counters"] = {"day": "2026-12-14", "added": 1, "removed": 0}
    store.save()
    again = StateStore(tmp_path)
    assert again.data["order"] == ["a"]
    assert again.data["counters"]["added"] == 1
