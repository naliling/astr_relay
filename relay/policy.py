"""模型池的自动分工与轮换。

三条硬约束（来自需求，不是偏好）：

1. 配置里没有任何“选模型”的项：池子从宿主已配置的 chat provider 自动发现。
2. 统计与选择以“对话模型”为唯一主维度。
3. 份额必须收敛，且等额时严格交替：赤字轮换 + 宿主顺序游标。

本模块不 import astrbot：宿主对象按鸭子类型读取，单测可以直接喂假对象。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence

CHAT_PROVIDER_TYPE = "chat_completion"

#: 配额类错误关键词：命中即立刻冷却，不等连续失败计数。
QUOTA_HINTS = (
    "429",
    "quota",
    "rate limit",
    "rate_limit",
    "exceeded",
    "insufficient",
    "balance",
    "余额",
    "超出",
    "欠费",
)


def _cfg(provider: Any) -> Dict[str, Any]:
    cfg = getattr(provider, "provider_config", None)
    return cfg if isinstance(cfg, dict) else {}


def describe_provider(provider: Any) -> Optional[Dict[str, Any]]:
    """把一个宿主 provider 压成选择器要用的字段；非 chat 类型返回 None。"""
    cfg = _cfg(provider)
    meta = None
    try:
        meta = provider.meta()
    except Exception:
        meta = None

    provider_type = getattr(meta, "provider_type", None)
    type_value = getattr(provider_type, "value", provider_type)
    if not type_value:
        type_value = cfg.get("provider_type") or cfg.get("type") or CHAT_PROVIDER_TYPE
    if str(type_value) != CHAT_PROVIDER_TYPE:
        return None

    provider_id = str(getattr(meta, "id", "") or cfg.get("id") or "")
    if not provider_id:
        return None

    model = str(getattr(meta, "model", "") or "")
    if not model:
        try:
            model = str(provider.get_model() or "")
        except Exception:
            model = ""
    if not model:
        model_cfg = cfg.get("model_config") or {}
        if isinstance(model_cfg, dict):
            model = str(model_cfg.get("model", "") or "")

    # 与宿主 astr_main_agent.providers.supports_modality 完全一致：
    # 空列表是历史迁移的“未配置”，按支持处理。
    modalities = cfg.get("modalities", None)
    supports_image = modalities == [] or (
        isinstance(modalities, list) and "image" in modalities
    )

    try:
        limit = int(cfg.get("max_context_tokens", 0) or 0)
    except (TypeError, ValueError):
        limit = 0

    return {
        "provider_id": provider_id,
        "model": model,
        "adapter": str(getattr(meta, "type", "") or cfg.get("type") or ""),
        "supports_image": supports_image,
        "context_limit": limit,
    }


@dataclass
class Slot:
    """池中的一个对话模型。身份只认 provider_id。"""

    provider_id: str
    model: str = ""
    adapter: str = ""
    share: float = 1.0
    enabled: bool = True
    supports_image: bool = False
    context_limit: int = 0
    used_tokens: int = 0
    used_requests: int = 0
    failures: int = 0
    cooldown_until: float = 0.0
    pinned_until: float = 0.0
    degraded: float = 1.0
    last_used: float = 0.0
    last_error: str = ""

    @property
    def name(self) -> str:
        return self.model or self.provider_id


class ModelPool:
    """按“当日用量”做赤字轮换的模型池。"""

    def __init__(
        self,
        *,
        failure_limit: int = 3,
        cooldown_base: float = 30.0,
        cooldown_max: float = 600.0,
    ) -> None:
        self.slots: Dict[str, Slot] = {}
        self.order: List[str] = []
        self.last_pick: str = ""
        self.failure_limit = max(1, int(failure_limit))
        self.cooldown_base = max(1.0, float(cooldown_base))
        self.cooldown_max = max(self.cooldown_base, float(cooldown_max))

    # ── 发现与同步 ────────────────────────────────────────────────
    def sync(self, providers: Iterable[Any]) -> Dict[str, Any]:
        """按宿主 provider 列表重建槽位；已有用量保留，顺序直接采用宿主顺序。"""
        found: Dict[str, Dict[str, Any]] = {}
        for provider in providers:
            try:
                info = describe_provider(provider)
            except Exception:
                info = None
            if info:
                found.setdefault(info["provider_id"], info)

        previous = [pid for pid in self.order if pid in self.slots]
        added: List[str] = []
        removed: List[str] = []

        for pid, info in found.items():
            slot = self.slots.get(pid)
            if slot is None:
                slot = Slot(provider_id=pid)
                self.slots[pid] = slot
                added.append(pid)
            slot.model = info["model"] or slot.model
            slot.adapter = info["adapter"] or slot.adapter
            slot.supports_image = info["supports_image"]
            slot.context_limit = info["context_limit"]

        for pid in list(self.slots):
            if pid not in found:
                self.slots.pop(pid, None)
                removed.append(pid)

        self.order = list(found.keys())
        surviving_previous = [pid for pid in previous if pid in found]
        order_changed = surviving_previous != self.order
        if self.last_pick not in self.slots:
            self.last_pick = ""
        self._equalize()
        return {
            "added": added,
            "removed": removed,
            "order_changed": order_changed,
            "order": list(self.order),
        }

    def _equalize(self) -> None:
        n = max(1, len(self.slots))
        for slot in self.slots.values():
            slot.share = 1.0 / n

    # ── 选择 ──────────────────────────────────────────────────────
    def _live(self, now: float) -> List[Slot]:
        return [
            s
            for s in self.slots.values()
            if s.enabled and s.cooldown_until <= now
        ]

    @staticmethod
    def _used(slot: Slot, metric: str) -> int:
        return slot.used_tokens if metric == "tokens" else slot.used_requests

    @staticmethod
    def _metric(slots: Iterable[Slot]) -> str:
        return "tokens" if any(s.used_tokens > 0 for s in slots) else "requests"

    def _rotate(self, candidates: Sequence[Slot]) -> Slot:
        rank = {pid: i for i, pid in enumerate(self.order)}
        if len(candidates) == 1:
            return candidates[0]
        if self.last_pick in rank:
            start = rank[self.last_pick]
            width = max(1, len(self.order))
            ordered = sorted(
                candidates,
                key=lambda s: (rank.get(s.provider_id, 10**6) - start - 1) % width,
            )
            return ordered[0]
        return min(candidates, key=lambda s: rank.get(s.provider_id, 10**6))

    def pick(
        self,
        *,
        need_image: bool = False,
        context_chars: int = 0,
        now: Optional[float] = None,
    ) -> Optional[Slot]:
        """选出本次请求使用的对话模型；无可用槽位时返回 None（交回宿主）。"""
        now = time.time() if now is None else now
        pool = self._live(now)
        if not pool:
            return None

        if need_image:
            vision = [s for s in pool if s.supports_image]
            if vision:
                pool = vision

        if context_chars and context_chars > 0:
            fits = [
                s for s in pool if not s.context_limit or s.context_limit >= context_chars
            ]
            if fits:
                pool = fits

        pinned = [s for s in pool if s.pinned_until > now]
        if pinned:
            chosen = self._rotate(pinned)
            self.last_pick = chosen.provider_id
            return chosen

        metric = self._metric(pool)
        total = sum(self._used(s, metric) for s in pool)
        share_sum = sum(max(0.01, s.share * s.degraded) for s in pool) or 1.0

        scored: List[Any] = []
        for slot in pool:
            weight = max(0.01, slot.share * slot.degraded)
            expected = (weight / share_sum) * (total + 1)
            scored.append((expected - self._used(slot, metric), slot))
        best_credit = max(c for c, _ in scored)
        tied = [s for c, s in scored if best_credit - c <= 1e-9]
        chosen = self._rotate(tied)
        self.last_pick = chosen.provider_id
        return chosen

    # ── 记账回调 ──────────────────────────────────────────────────
    def record_request(self, provider_id: str, *, now: Optional[float] = None) -> None:
        slot = self.slots.get(provider_id)
        if slot is None:
            return
        slot.used_requests += 1
        slot.last_used = time.time() if now is None else now

    def record_usage(self, provider_id: str, *, tokens: int = 0, now: Optional[float] = None) -> None:
        slot = self.slots.get(provider_id)
        if slot is None:
            return
        if tokens > 0:
            slot.used_tokens += int(tokens)
        slot.last_used = time.time() if now is None else now

    def record_failure(
        self,
        provider_id: str,
        *,
        reason: str = "",
        now: Optional[float] = None,
        quota_guard: bool = True,
    ) -> Optional[Slot]:
        slot = self.slots.get(provider_id)
        if slot is None:
            return None
        now = time.time() if now is None else now
        slot.failures += 1
        slot.last_error = str(reason)[:200]
        lowered = str(reason).lower()
        quota = quota_guard and any(hint in lowered for hint in QUOTA_HINTS)
        if quota or slot.failures >= self.failure_limit:
            extra = max(0, slot.failures - self.failure_limit)
            delay = min(self.cooldown_base * (2**extra), self.cooldown_max)
            slot.cooldown_until = now + delay
            slot.degraded = max(0.25, slot.degraded * 0.5)
        return slot

    def record_success(self, provider_id: str, *, now: Optional[float] = None) -> None:
        slot = self.slots.get(provider_id)
        if slot is None:
            return
        slot.failures = 0
        slot.degraded = min(1.0, slot.degraded + 0.1)
        slot.last_used = time.time() if now is None else now

    # ── 日切与运维 ────────────────────────────────────────────────
    def reset_day(self) -> None:
        for slot in self.slots.values():
            slot.used_tokens = 0
            slot.used_requests = 0
            slot.failures = 0
            slot.cooldown_until = 0.0
            slot.pinned_until = 0.0
            slot.degraded = 1.0
            slot.last_error = ""
        self._equalize()

    def snapshot(self, *, now: Optional[float] = None) -> List[Dict[str, Any]]:
        now = time.time() if now is None else now
        metric = self._metric(self.slots.values())
        total = sum(self._used(s, metric) for s in self.slots.values())
        share_sum = sum(max(0.01, s.share * s.degraded) for s in self.slots.values()) or 1.0
        rows: List[Dict[str, Any]] = []
        for pid in self.order:
            slot = self.slots.get(pid)
            if slot is None:
                continue
            used = self._used(slot, metric)
            rows.append(
                {
                    "provider_id": slot.provider_id,
                    "model": slot.model,
                    "adapter": slot.adapter,
                    "enabled": slot.enabled,
                    "supports_image": slot.supports_image,
                    "context_limit": slot.context_limit,
                    "target_share": round(max(0.01, slot.share * slot.degraded) / share_sum, 4),
                    "actual_share": round(used / total, 4) if total else 0.0,
                    "used_tokens": slot.used_tokens,
                    "used_requests": slot.used_requests,
                    "failures": slot.failures,
                    "degraded": round(slot.degraded, 3),
                    "cooldown_remaining": max(0, int(slot.cooldown_until - now)),
                    "last_error": slot.last_error,
                }
            )
        return rows
