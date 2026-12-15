"""每个配置文件的对话模型池与四种轮换模式。

模式：
- tokens（tok）：当前模型在本轮累计消耗达到阈值后切换下一个模型
- count（次）：当前模型连续服务达到次数后切换下一个模型（默认 25 次）
- time（时分）：每 N 分钟切换一次（默认 360 = 6 小时），按日切时刻对齐
- day（天）：每 N 天切换一次（默认 1 天）
- deepseek（省钱）：DeepSeek 官方峰时用备用模型、谷时用 deepseek（自动按 provider_id 识别，不加配置项）

池子固定为 [主对话模型, 回退对话模型的第一个]，来回循环；
主模型留空时取宿主第一个 chat 模型；回退第一个为空或与主模型相同时退化成单模型。
配置从宿主配置文件解析（兼容 4.30 agent / 4.29 agent_runner / 旧版 provider_settings），
插件配置里没有任何选模型的项。

本模块不 import astrbot：宿主对象按鸭子类型读取，单测可以直接喂假对象。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

CHAT_PROVIDER_TYPE = "chat_completion"
MODES = ("tokens", "count", "time", "day", "deepseek")
MODE_LABELS = {
    "tokens": "按 Token",
    "count": "按次",
    "time": "按时分",
    "day": "按天",
    "deepseek": "DeepSeek 省钱（避峰）",
}
DEFAULT_MODE = "count"
DEFAULT_COUNT = 25
DEFAULT_TOKENS = 1_000_000
DEFAULT_MINUTES = 360
DEFAULT_DAYS = 1

# DeepSeek 官方高峰：UTC 01:00-04:00 与 06:00-10:00，周一至周五（中国法定节假日除外）；
# 即北京时间工作日 09:00-12:00、14:00-18:00，其余时间和周末为谷（半价）。固定 UTC 判断，不依赖系统时区。
DEEPSEEK_PEAK_WINDOWS_UTC = ((1, 4), (6, 10))
DEEPSEEK_HINT = "deepseek"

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


# ── 宿主默认配置读取 ──────────────────────────────────────────────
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

    # 与宿主 supports_modality 一致：空列表是历史迁移的“未配置”，按支持处理。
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


def read_profile_models(config: Any) -> Tuple[str, List[str]]:
    """从宿主配置文件里取主对话模型与回退对话模型列表（兼容三代键位）。"""
    if not isinstance(config, dict):
        return "", []
    for container_key in ("agent", "agent_runner"):
        container = config.get(container_key)
        if isinstance(container, dict):
            inner = container.get("config")
            if isinstance(inner, dict):
                model = inner.get("model")
                if isinstance(model, dict) and (
                    "provider_id" in model or "fallback_provider_ids" in model
                ):
                    main = str(model.get("provider_id") or "")
                    fb = model.get("fallback_provider_ids") or []
                    fallbacks = [str(x) for x in fb if x] if isinstance(fb, list) else []
                    return main, fallbacks
    ps = config.get("provider_settings")
    if isinstance(ps, dict) and (
        "default_provider_id" in ps or "fallback_chat_models" in ps
    ):
        main = str(ps.get("default_provider_id") or "")
        fb = ps.get("fallback_chat_models") or []
        fallbacks = [str(x) for x in fb if x] if isinstance(fb, list) else []
        return main, fallbacks
    return "", []


def pool_ids(main: str, fallbacks: Sequence[str], default_id: str = "") -> List[str]:
    """池子：[主对话模型, 回退对话模型的第一个]，去重。"""
    ids: List[str] = []
    primary = str(main or "") or str(default_id or "")
    if primary:
        ids.append(primary)
    if fallbacks:
        first = str(fallbacks[0] or "")
        if first and first not in ids:
            ids.append(first)
    return ids


def rotation_settings(config: Any) -> Dict[str, Any]:
    """从插件配置里读四模式轮换参数；越界值收敛到合法区间。"""
    cfg = config if isinstance(config, dict) else {}

    def _int(key: str, default: int, lo: int, hi: int) -> int:
        try:
            value = int(cfg.get(key, default))
        except Exception:
            value = default
        return max(lo, min(hi, value))

    mode = str(cfg.get("rotate_mode") or DEFAULT_MODE)
    if mode not in MODES:
        mode = DEFAULT_MODE
    return {
        "mode": mode,
        "count": _int("rotate_count", DEFAULT_COUNT, 1, 100000),
        "tokens": _int("rotate_tokens", DEFAULT_TOKENS, 1, 10**12),
        "minutes": _int("rotate_minutes", DEFAULT_MINUTES, 1, 60 * 24 * 365),
        "days": _int("rotate_days", DEFAULT_DAYS, 1, 3650),
    }


def is_deepseek_provider(provider_id: str, model: str = "") -> bool:
    """自动识别 deepseek：provider_id 或模型名含 deepseek（不区分大小写），无需选模型配置项。"""
    return DEEPSEEK_HINT in (str(provider_id or "") + " " + str(model or "")).lower()


def is_deepseek_peak(now: float) -> bool:
    """按 DeepSeek 官方规则判断当前是否为高峰（贵）时段：UTC 工作日 01-04、06-10 点。"""
    try:
        utc = datetime.fromtimestamp(float(now), timezone.utc)
    except Exception:
        return False
    if utc.weekday() >= 5:  # 周六周日全天空闲
        return False
    return any(start <= utc.hour < end for start, end in DEEPSEEK_PEAK_WINDOWS_UTC)


def deepseek_next_switch_seconds(now: float):
    """距离下一次 DeepSeek 峰/谷切换还有多少秒，供面板显示；算不出来返回 None。"""
    try:
        utc = datetime.fromtimestamp(float(now), timezone.utc)
        target = not is_deepseek_peak(now)
        cur = utc.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        for _ in range(24 * 8):
            if is_deepseek_peak(cur.timestamp()) == target:
                return max(0.0, cur.timestamp() - float(now))
            cur += timedelta(hours=1)
    except Exception:
        return None
    return None


def day_ordinal(day_key: str) -> int:
    try:
        return date.fromisoformat(str(day_key)).toordinal()
    except Exception:
        return 0


# ── 宿主 provider 目录 + 健康状态 ─────────────────────────────────
@dataclass
class Slot:
    provider_id: str
    model: str = ""
    adapter: str = ""
    enabled: bool = True
    supports_image: bool = False
    context_limit: int = 0
    failures: int = 0
    cooldown_until: float = 0.0
    last_used: float = 0.0
    last_error: str = ""


class ProviderCatalog:
    """宿主 chat provider 目录与冷却状态（与轮换池无关的共享健康层）。"""

    def __init__(
        self,
        *,
        failure_limit: int = 3,
        cooldown_base: float = 30.0,
        cooldown_max: float = 600.0,
    ) -> None:
        self.slots: Dict[str, Slot] = {}
        self.order: List[str] = []
        self.failure_limit = max(1, int(failure_limit))
        self.cooldown_base = max(1.0, float(cooldown_base))
        self.cooldown_max = max(self.cooldown_base, float(cooldown_max))

    def sync(self, providers: Any) -> Dict[str, Any]:
        found: Dict[str, Dict[str, Any]] = {}
        for provider in providers or []:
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
        return {
            "added": added,
            "removed": removed,
            "order_changed": surviving_previous != self.order,
            "order": list(self.order),
        }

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
        return slot

    def record_success(self, provider_id: str, *, now: Optional[float] = None) -> None:
        slot = self.slots.get(provider_id)
        if slot is None:
            return
        slot.failures = 0
        slot.last_used = time.time() if now is None else now

    def snapshot(self, *, now: Optional[float] = None) -> List[Dict[str, Any]]:
        now = time.time() if now is None else now
        rows: List[Dict[str, Any]] = []
        for pid in self.order:
            slot = self.slots.get(pid)
            if slot is None:
                continue
            rows.append(
                {
                    "provider_id": slot.provider_id,
                    "model": slot.model,
                    "adapter": slot.adapter,
                    "enabled": slot.enabled,
                    "supports_image": slot.supports_image,
                    "context_limit": slot.context_limit,
                    "failures": slot.failures,
                    "cooldown_remaining": max(0, int(slot.cooldown_until - now)),
                    "last_error": slot.last_error,
                }
            )
        return rows


# ── 每个配置文件的轮换状态 ────────────────────────────────────────
@dataclass
class PickResult:
    provider_id: str
    model: str = ""
    profile_id: str = ""
    profile_name: str = ""
    index: int = 0
    mode: str = DEFAULT_MODE
    temporary: bool = False


class ProfileRotations:
    """按配置文件维护轮换池与进度，全部状态可序列化进 state.json。"""

    def __init__(self, *, on_change=None) -> None:
        self.rotations: Dict[str, Dict[str, Any]] = {}
        self._on_change = on_change

    # ── 持久化 ────────────────────────────────────────────────────
    def load(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        for key, val in data.items():
            if not isinstance(val, dict):
                continue
            self.rotations[str(key)] = {
                "name": str(val.get("name") or ""),
                "pool": [str(x) for x in (val.get("pool") or []) if x],
                "index": int(val.get("index", 0) or 0),
                "count": int(val.get("count", 0) or 0),
                "tokens": int(val.get("tokens", 0) or 0),
                "day": str(val.get("day") or ""),
                "anchor_day": val.get("anchor_day"),
            }

    def dump(self) -> Dict[str, Any]:
        return {
            key: {
                "name": val.get("name", ""),
                "pool": list(val.get("pool") or []),
                "index": int(val.get("index", 0) or 0),
                "count": int(val.get("count", 0) or 0),
                "tokens": int(val.get("tokens", 0) or 0),
                "day": val.get("day", ""),
                "anchor_day": val.get("anchor_day"),
            }
            for key, val in self.rotations.items()
        }

    def _changed(self) -> None:
        if callable(self._on_change):
            try:
                self._on_change()
            except Exception:
                pass

    def get(self, profile_id: str) -> Optional[Dict[str, Any]]:
        return self.rotations.get(profile_id)

    # ── 同步配置 ──────────────────────────────────────────────────
    def sync_profile(
        self,
        profile_id: str,
        *,
        name: str,
        main: str,
        fallbacks: Sequence[str],
        default_id: str = "",
    ) -> Dict[str, Any]:
        pool = pool_ids(main, fallbacks, default_id)
        existing = self.rotations.get(profile_id)
        if existing is None:
            self.rotations[profile_id] = {
                "name": name,
                "pool": pool,
                "index": 0,
                "count": 0,
                "tokens": 0,
                "day": "",
                "anchor_day": None,
            }
            if pool:
                self._changed()
            return {
                "added": list(pool),
                "removed": [],
                "order_changed": bool(pool),
                "order": list(pool),
            }
        old_pool = list(existing.get("pool") or [])
        added = [p for p in pool if p not in old_pool]
        removed = [p for p in old_pool if p not in pool]
        order_changed = pool != old_pool
        existing["name"] = name
        if order_changed:
            existing["pool"] = pool
            existing["index"] = 0
            existing["count"] = 0
            existing["tokens"] = 0
            existing["day"] = ""
            existing["anchor_day"] = None
            self._changed()
        return {
            "added": added,
            "removed": removed,
            "order_changed": order_changed,
            "order": list(pool),
        }

    # ── 内部：日切与模式索引 ──────────────────────────────────────
    @staticmethod
    def _roll_day(state: Dict[str, Any], day_key: str, mode: str) -> None:
        if state.get("day") == day_key:
            return
        state["day"] = day_key
        if mode in ("count", "tokens"):
            state["index"] = 0
            state["count"] = 0
            state["tokens"] = 0

    @staticmethod
    def _compute_index(
        state: Dict[str, Any],
        *,
        mode: str,
        now: float,
        day_start: float,
        minutes: int,
        days: int,
        ordinal: int,
        pool_len: int,
        pool: Sequence[str] = (),
    ) -> int:
        if pool_len <= 1:
            return 0
        if mode == "deepseek":
            deep_idxs = [i for i, pid in enumerate(pool) if is_deepseek_provider(pid, "")]
            if not deep_idxs:
                return 0  # 池内无 deepseek：保持主模型，退化不影响可用性
            if is_deepseek_peak(now):
                others = [i for i in range(len(pool)) if i not in deep_idxs]
                return others[0] if others else 0  # 峰时：避开 deepseek，用另一个
            return deep_idxs[0]  # 谷时：用 deepseek 省一半
        if mode == "time":
            elapsed = max(0.0, float(now) - float(day_start))
            block = int(elapsed // max(60.0, float(minutes) * 60.0))
            return block % pool_len
        if mode == "day":
            anchor = state.get("anchor_day")
            if anchor is None:
                state["anchor_day"] = ordinal
                anchor = ordinal
            try:
                anchor = int(anchor)
            except Exception:
                anchor = ordinal
                state["anchor_day"] = anchor
            step = max(1, int(days))
            return (max(0, ordinal - anchor) // step) % pool_len
        return int(state.get("index", 0) or 0) % pool_len

    def pick(
        self,
        profile_id: str,
        *,
        catalog: ProviderCatalog,
        settings: Dict[str, Any],
        now: float,
        day_key: str,
        day_start: float,
        need_image: bool = False,
        context_chars: int = 0,
    ) -> Optional[PickResult]:
        state = self.rotations.get(profile_id)
        if state is None:
            return None
        mode = settings["mode"]
        ordinal = day_ordinal(day_key)
        self._roll_day(state, day_key, mode)
        pool = [p for p in (state.get("pool") or []) if p in catalog.slots]
        if not pool:
            return None
        pool_len = len(pool)
        idx = self._compute_index(
            state,
            mode=mode,
            now=now,
            day_start=day_start,
            minutes=settings["minutes"],
            days=settings["days"],
            ordinal=ordinal,
            pool_len=pool_len,
            pool=pool,
        )
        if idx != int(state.get("index", 0) or 0):
            state["count"] = 0
            state["tokens"] = 0
        state["index"] = idx

        ordered = [pool[(idx + i) % pool_len] for i in range(pool_len)]

        def usable(pid: str) -> bool:
            slot = catalog.slots.get(pid)
            return bool(slot and slot.enabled and slot.cooldown_until <= now)

        live = [pid for pid in ordered if usable(pid)]
        if not live:
            return None

        def fits(pid: str) -> bool:
            slot = catalog.slots[pid]
            if need_image and not slot.supports_image:
                return False
            if context_chars > 0 and slot.context_limit and slot.context_limit < context_chars:
                return False
            return True

        filtered = [pid for pid in live if fits(pid)]
        candidates = filtered if filtered else live
        chosen = candidates[0]
        slot = catalog.slots[chosen]
        return PickResult(
            provider_id=chosen,
            model=slot.model,
            profile_id=profile_id,
            profile_name=str(state.get("name") or ""),
            index=idx,
            mode=mode,
            temporary=chosen != pool[idx],
        )

    # ── 记账回调（按配置文件） ────────────────────────────────────
    def record_request(
        self,
        profile_id: str,
        provider_id: str,
        *,
        settings: Dict[str, Any],
        day_key: str,
        now: float,
    ) -> bool:
        state = self.rotations.get(profile_id)
        if state is None:
            return False
        mode = settings["mode"]
        self._roll_day(state, day_key, mode)
        state["count"] = int(state.get("count", 0) or 0) + 1
        switched = False
        pool = list(state.get("pool") or [])
        if (
            mode == "count"
            and len(pool) > 1
            and int(state.get("count", 0)) >= max(1, int(settings["count"]))
        ):
            state["index"] = (int(state.get("index", 0) or 0) + 1) % len(pool)
            state["count"] = 0
            state["tokens"] = 0
            switched = True
        self._changed()
        return switched

    def record_tokens(
        self,
        profile_id: str,
        provider_id: str,
        tokens: int,
        *,
        settings: Dict[str, Any],
        day_key: str,
        now: float,
    ) -> bool:
        state = self.rotations.get(profile_id)
        if state is None or tokens <= 0:
            return False
        mode = settings["mode"]
        self._roll_day(state, day_key, mode)
        state["tokens"] = int(state.get("tokens", 0) or 0) + int(tokens)
        switched = False
        pool = list(state.get("pool") or [])
        if (
            mode == "tokens"
            and len(pool) > 1
            and int(state.get("tokens", 0)) >= max(1, int(settings["tokens"]))
        ):
            state["index"] = (int(state.get("index", 0) or 0) + 1) % len(pool)
            state["count"] = 0
            state["tokens"] = 0
            switched = True
        self._changed()
        return switched

    # ── 面板描述 ──────────────────────────────────────────────────
    def describe(
        self,
        profile_id: str,
        *,
        catalog: ProviderCatalog,
        settings: Dict[str, Any],
        now: float,
        day_key: str,
        day_start: float,
    ) -> Optional[Dict[str, Any]]:
        state = self.rotations.get(profile_id)
        if state is None:
            return None
        mode = settings["mode"]
        ordinal = day_ordinal(day_key)
        self._roll_day(state, day_key, mode)
        pool = list(state.get("pool") or [])
        pool_len = max(1, len(pool))
        idx = self._compute_index(
            state,
            mode=mode,
            now=now,
            day_start=day_start,
            minutes=settings["minutes"],
            days=settings["days"],
            ordinal=ordinal,
            pool_len=pool_len,
            pool=pool,
        )
        state["index"] = idx
        current_id = pool[idx] if pool else ""
        current_slot = catalog.slots.get(current_id) if current_id else None
        count_used = int(state.get("count", 0) or 0)
        tokens_used = int(state.get("tokens", 0) or 0)

        remaining_requests = max(0, int(settings["count"]) - count_used)
        remaining_tokens = max(0, int(settings["tokens"]) - tokens_used)
        next_switch_seconds: Optional[float] = None
        if mode == "time" and len(pool) > 1:
            block = max(60.0, float(settings["minutes"]) * 60.0)
            elapsed = max(0.0, float(now) - float(day_start))
            next_switch_seconds = block - (elapsed % block)
        elif mode == "deepseek" and len(pool) > 1:
            next_switch_seconds = deepseek_next_switch_seconds(now)
        elif mode == "day" and len(pool) > 1:
            anchor = state.get("anchor_day")
            if anchor is None:
                anchor = ordinal
                state["anchor_day"] = anchor
            step = max(1, int(settings["days"]))
            with_time = time.localtime(now)
            day_end = time.mktime(
                (with_time.tm_year, with_time.tm_mon, with_time.tm_mday, 0, 0, 0, 0, 0, -1)
            )
            # 粗略按天切时刻估算剩余秒
            days_into = max(0, ordinal - int(anchor)) % step
            next_switch_seconds = max(0.0, (step - days_into) * 86400.0 - (now - day_end))

        pool_rows: List[Dict[str, Any]] = []
        for i, pid in enumerate(pool):
            slot = catalog.slots.get(pid)
            pool_rows.append(
                {
                    "provider_id": pid,
                    "model": slot.model if slot else "",
                    "role": "主模型" if i == 0 else "回退第一个",
                    "in_pool": True,
                    "is_current": i == idx,
                }
            )
        return {
            "profile_id": profile_id,
            "name": str(state.get("name") or profile_id),
            "main": pool[0] if pool else "",
            "fallback": pool[1] if len(pool) > 1 else "",
            "pool": pool,
            "pool_rows": pool_rows,
            "mode": mode,
            "mode_label": MODE_LABELS.get(mode, mode),
            "current_provider_id": current_id,
            "current_model": (current_slot.model if current_slot else ""),
            "used_in_block": count_used if mode == "count" else tokens_used,
            "remaining_requests": remaining_requests,
            "remaining_tokens": remaining_tokens,
            "next_switch_seconds": next_switch_seconds,
            "count": count_used,
            "tokens": tokens_used,
            "day": str(state.get("day") or ""),
        }
