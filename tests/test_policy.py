from types import SimpleNamespace

from relay.policy import ModelPool, describe_provider


class FakeProvider:
    def __init__(self, pid, model, ptype="chat_completion", modalities=None, max_ctx=0):
        self.provider_config = {
            "id": pid,
            "modalities": modalities if modalities is not None else ["text"],
            "max_context_tokens": max_ctx,
        }
        self._meta = SimpleNamespace(
            id=pid, model=model, type="openai", provider_type=ptype
        )

    def meta(self):
        return self._meta

    def get_model(self):
        return self._meta.model


def test_describe_ignores_non_chat():
    assert describe_provider(FakeProvider("e", "embed", ptype="embedding")) is None
    info = describe_provider(FakeProvider("a", "m"))
    assert info["provider_id"] == "a"
    assert info["model"] == "m"


def test_sync_ignores_non_chat_and_keeps_order():
    pool = ModelPool()
    result = pool.sync(
        [
            FakeProvider("a", "m1"),
            FakeProvider("e", "embed", ptype="embedding"),
            FakeProvider("b", "m2"),
        ]
    )
    assert result["order"] == ["a", "b"]
    assert result["added"] == ["a", "b"]


def test_two_slots_alternate_strictly():
    pool = ModelPool()
    pool.sync([FakeProvider("a", "m1"), FakeProvider("b", "m2")])
    seq = []
    for _ in range(10):
        slot = pool.pick(now=1000.0)
        seq.append(slot.provider_id)
        pool.record_request(slot.provider_id, now=1000.0)
    assert seq == ["a", "b"] * 5


def test_host_order_change_is_followed():
    pool = ModelPool()
    pool.sync([FakeProvider("a", "m1"), FakeProvider("b", "m2")])
    assert pool.pick(now=1000.0).provider_id == "a"
    result = pool.sync([FakeProvider("b", "m2"), FakeProvider("a", "m1")])
    assert result["order"] == ["b", "a"]
    assert result["order_changed"] is True
    # 用量归零、无历史游标时按新顺序取第一个
    pool.reset_day()
    pool.last_pick = ""
    assert pool.pick(now=1000.0).provider_id == "b"


def test_image_requests_filter_to_vision_model():
    pool = ModelPool()
    pool.sync(
        [
            FakeProvider("a", "m1", modalities=["text"]),
            FakeProvider("b", "m2", modalities=["text", "image"]),
        ]
    )
    assert pool.pick(need_image=True, now=1000.0).provider_id == "b"


def test_legacy_empty_modalities_counts_as_vision():
    info = describe_provider(FakeProvider("a", "m1", modalities=[]))
    assert info["supports_image"] is True


def test_context_limit_filters_slot():
    pool = ModelPool()
    pool.sync(
        [
            FakeProvider("a", "m1", max_ctx=100),
            FakeProvider("b", "m2", max_ctx=10000),
        ]
    )
    assert pool.pick(context_chars=500, now=1000.0).provider_id == "b"


def test_quota_error_cools_immediately_and_picks_other():
    pool = ModelPool()
    pool.sync([FakeProvider("a", "m1"), FakeProvider("b", "m2")])
    slot = pool.record_failure("a", reason="HTTP 429 rate limit", now=1000.0)
    assert slot.cooldown_until > 1000.0
    assert pool.pick(now=1000.5).provider_id == "b"


def test_three_failures_cool_and_recover():
    pool = ModelPool()
    pool.sync([FakeProvider("a", "m1"), FakeProvider("b", "m2")])
    pool.record_failure("a", reason="boom", now=1000.0)
    pool.record_failure("a", reason="boom", now=1000.0)
    assert pool.slots["a"].cooldown_until == 0.0
    pool.record_failure("a", reason="boom", now=1000.0)
    assert pool.slots["a"].cooldown_until > 1000.0
    assert pool.pick(now=1001.0).provider_id == "b"
    # 冷却到期后回到池子（降权仍在，份额会随用量逐步补回）
    assert pool.slots["a"].cooldown_until <= 1000.0 + 61.0
    seen = []
    for _ in range(12):
        slot = pool.pick(now=1000.0 + 61.0)
        seen.append(slot.provider_id)
        pool.record_request(slot.provider_id, now=1000.0 + 61.0)
    assert "a" in seen and "b" in seen


def test_failure_with_quota_guard_off_does_not_cool_immediately():
    pool = ModelPool()
    pool.sync([FakeProvider("a", "m1"), FakeProvider("b", "m2")])
    slot = pool.record_failure("a", reason="429", now=1000.0, quota_guard=False)
    assert slot.cooldown_until == 0.0


def test_sync_removes_missing_model():
    pool = ModelPool()
    pool.sync([FakeProvider("a", "m1"), FakeProvider("b", "m2")])
    result = pool.sync([FakeProvider("a", "m1")])
    assert result["removed"] == ["b"]
    assert pool.order == ["a"]
