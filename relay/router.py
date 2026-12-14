"""把池子接到 AstrBot 的事件上：选模型、计数、归因、巡检。

选模型在 StarRequestSubStage 里完成（先于 ProcessStage 的 agent 阶段），写入
selected_provider 后由宿主的 select_chat_provider 读取；计数放在
OnLLMRequestEvent（真正发出请求才算一次），用量归因放在 OnLLMResponseEvent。
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional

PICK_KEY = "astr_relay:pick"
COUNT_KEY = "astr_relay:counted"
EST_KEY = "astr_relay:estimated"
SYNC_INTERVAL = 600.0
EVENT_KEEP = 200


def message_type_value(event: Any) -> str:
    try:
        mt = event.get_message_type()
        return str(getattr(mt, "value", mt) or "")
    except Exception:
        return ""


def event_text(event: Any) -> str:
    try:
        parts: List[str] = []
        for seg in event.get_messages() or []:
            name = type(seg).__name__
            if name == "Plain":
                parts.append(str(getattr(seg, "text", "") or ""))
        return "".join(parts)
    except Exception:
        return ""


def event_signals(event: Any) -> Dict[str, Any]:
    text = event_text(event)
    need_image = False
    try:
        for seg in event.get_messages() or []:
            if type(seg).__name__ == "Image":
                need_image = True
                break
    except Exception:
        need_image = False
    return {
        "text": text,
        "chars": len(text),
        "need_image": need_image,
        "group": message_type_value(event) == "group_message",
    }


def bot_of(event: Any) -> str:
    try:
        self_id = event.get_self_id()
        return str(self_id) if self_id else ""
    except Exception:
        return ""


def _response_text(response: Any) -> str:
    for attr in ("completion_text",):
        try:
            value = getattr(response, attr, None)
            if value:
                return str(value)
        except Exception:
            pass
    chain = getattr(response, "result_chain", None)
    if chain is not None:
        try:
            return str(chain)
        except Exception:
            pass
    return ""


class Router:
    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self._last_sync = 0.0
        self.events: Deque[Dict[str, Any]] = deque(maxlen=EVENT_KEEP)

    def note(self, kind: str, text: str, **extra: Any) -> None:
        entry: Dict[str, Any] = {"ts": time.time(), "kind": kind, "text": text}
        entry.update(extra)
        self.events.append(entry)

    # ── 巡检 ──────────────────────────────────────────────────────
    def sync(self, *, force: bool = False, now: Optional[float] = None) -> Dict[str, Any]:
        now = time.time() if now is None else now
        if not force and now - self._last_sync < self.plugin.sync_interval:
            return {"skipped": True}
        try:
            providers = list(self.plugin.context.get_all_providers())
        except Exception:
            providers = []
        result = self.plugin.pool.sync(providers)
        self._last_sync = now
        try:
            snap = self.plugin.ledger.snapshot()
            self.plugin.state.apply_sync(
                result, self.plugin.pool.snapshot(), snap, now=now
            )
        except Exception:
            pass
        if result.get("added"):
            self.note("add", "+ " + ", ".join(result["added"]), ids=result["added"])
        if result.get("removed"):
            self.note("remove", "- " + ", ".join(result["removed"]), ids=result["removed"])
        if result.get("order_changed"):
            self.note("reorder", "顺序跟随宿主", order=result.get("order"))
        return result

    def _available(self, provider_id: str) -> bool:
        if provider_id not in self.plugin.pool.slots:
            return False
        try:
            return self.plugin.context.get_provider_by_id(provider_id) is not None
        except Exception:
            return False

    # ── 选模型 ────────────────────────────────────────────────────
    async def on_event(self, event: Any) -> None:
        if not self.plugin.enabled:
            return
        now = time.time()
        if now - self._last_sync >= self.plugin.sync_interval:
            self.sync(force=True, now=now)
        signals = event_signals(event)
        pick = self.plugin.pool.pick(
            need_image=signals["need_image"],
            context_chars=signals["chars"],
            now=now,
        )
        if pick is None:
            return
        if not self._available(pick.provider_id):
            self.sync(force=True, now=time.time())
            pick = self.plugin.pool.pick(
                need_image=signals["need_image"],
                context_chars=signals["chars"],
                now=time.time(),
            )
            if pick is None or not self._available(pick.provider_id):
                self.note("stale", "选中的模型已不存在，交回宿主默认")
                return
        event.set_extra("selected_provider", pick.provider_id)
        event.set_extra(
            PICK_KEY,
            {
                "provider_id": pick.provider_id,
                "model": pick.model,
                "at": now,
                "chars": signals["chars"],
            },
        )

    # ── 计数 ──────────────────────────────────────────────────────
    async def on_llm_request(self, event: Any, req: Any = None) -> None:
        if not self.plugin.enabled:
            return
        if event.get_extra(COUNT_KEY):
            return
        pick = event.get_extra(PICK_KEY)
        if isinstance(pick, dict) and pick.get("provider_id"):
            provider_id = str(pick["provider_id"])
            model = str(pick.get("model") or "")
        else:
            provider_id = str(event.get_extra("selected_provider") or "unmanaged")
            model = ""
        event.set_extra(COUNT_KEY, True)
        bot = bot_of(event)
        self.plugin.ledger.record_request(provider_id, model=model, bot=bot)
        self.plugin.pool.record_request(provider_id)

    async def on_llm_response(self, event: Any, response: Any = None) -> None:
        if not self.plugin.enabled:
            return
        pick = event.get_extra(PICK_KEY)
        if not isinstance(pick, dict) or not pick.get("provider_id"):
            return
        provider_id = str(pick.get("provider_id"))
        model = str(pick.get("model") or "")
        bot = bot_of(event)
        usage = getattr(response, "usage", None)
        if usage is not None:
            try:
                in_other = int(getattr(usage, "input_other", 0) or 0)
                in_cached = int(getattr(usage, "input_cached", 0) or 0)
                out = int(getattr(usage, "output", 0) or 0)
            except Exception:
                in_other = in_cached = out = 0
            tokens = self.plugin.ledger.record_usage(
                provider_id,
                input_other=in_other,
                input_cached=in_cached,
                output=out,
                model=model,
                bot=bot,
            )
            if tokens:
                self.plugin.pool.record_usage(provider_id, tokens=tokens)
        elif not event.get_extra(EST_KEY):
            chars = int(pick.get("chars") or 0)
            self.plugin.ledger.record_estimate(
                provider_id, chars=chars, model=model, bot=bot
            )
            event.set_extra(EST_KEY, True)

        role = str(getattr(response, "role", "") or "")
        if role == "err":
            text = _response_text(response) or "error"
            self.plugin.ledger.record_failure(provider_id, model=model, bot=bot)
            self.plugin.pool.record_failure(
                provider_id,
                reason=text,
                quota_guard=self.plugin.quota_guard,
            )
            self.note("failure", (model or provider_id) + ": " + text[:120])
        else:
            self.plugin.pool.record_success(provider_id)
