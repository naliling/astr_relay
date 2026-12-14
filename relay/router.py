"""把配置文件模型池接到 AstrBot 事件上：选模型、按次/token/时分/天轮换、计数、归因。

选模型在 StarRequestSubStage（on_message）完成，先于 ProcessStage 的 agent 阶段：
写入 selected_provider 后由宿主的 select_chat_provider 读取；计数放在
OnLLMRequestEvent（真正发出请求才算一次），用量归因放在 OnLLMResponseEvent。
每个请求按事件所属配置文件（主对话模型 + 回退对话模型第一个）选择模型。
"""

from __future__ import annotations

import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional

from .policy import (
    MODE_LABELS,
    PickResult,
    ProfileRotations,
    ProviderCatalog,
    read_profile_models,
    rotation_settings,
)

PICK_KEY = "astr_relay:pick"
COUNT_KEY = "astr_relay:counted"
RESPONSE_KEY = "astr_relay:responded"
EST_KEY = "astr_relay:estimated"
SYNC_INTERVAL = 600.0
EVENT_KEEP = 200
DEFAULT_PROFILE_NAME = "默认配置文件"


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
            if type(seg).__name__ == "Plain":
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
    """bot 标识统一用平台实例配置 id（如 露娜）；补账从 umo 只能拿到这一段。"""
    platform_id = ""
    try:
        fn = getattr(event, "get_platform_id", None)
        if callable(fn):
            platform_id = str(fn() or "")
    except Exception:
        platform_id = ""
    if not platform_id:
        try:
            meta = getattr(event, "platform_meta", None)
            platform_id = str(getattr(meta, "id", "") or "") if meta is not None else ""
        except Exception:
            platform_id = ""
    if platform_id:
        return platform_id
    try:
        sid = event.get_self_id()
        return str(sid) if sid else ""
    except Exception:
        return ""


def _profile_name(profile_id: str, raw_name: Any) -> str:
    if profile_id == "default":
        return DEFAULT_PROFILE_NAME
    name = str(raw_name or "")
    if not name or name == profile_id:
        return profile_id
    return name


def host_profiles(context: Any) -> List[Dict[str, Any]]:
    """列出宿主所有配置文件及其主/回退模型（兼容无配置管理器的测试上下文）。"""
    infos: List[Dict[str, Any]] = []
    mgr = getattr(context, "astrbot_config_mgr", None) if context is not None else None
    if mgr is not None:
        confs: Dict[str, Any] = {}
        try:
            confs = getattr(mgr, "confs", {}) or {}
        except Exception:
            confs = {}
        conf_list: List[Any] = []
        try:
            conf_list = list(mgr.get_conf_list() or [])
        except Exception:
            conf_list = []
        seen = set()

        def _add(pid: str, raw_name: Any, cfg: Any) -> None:
            if pid in seen:
                return
            seen.add(pid)
            main, fallbacks = read_profile_models(cfg)
            infos.append(
                {
                    "id": pid,
                    "name": _profile_name(pid, raw_name),
                    "main": main,
                    "fallbacks": fallbacks,
                }
            )

        for item in conf_list:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("id") or "default") or "default"
            _add(pid, item.get("name"), confs.get(pid))
        for pid, cfg in confs.items():
            _add(str(pid), str(pid), cfg)

    if not infos:
        cfg = None
        if context is not None:
            get_conf = getattr(context, "get_config", None)
            if callable(get_conf):
                try:
                    cfg = get_conf()
                except Exception:
                    cfg = None
        main, fallbacks = read_profile_models(cfg)
        infos.append(
            {
                "id": "default",
                "name": DEFAULT_PROFILE_NAME,
                "main": main,
                "fallbacks": fallbacks,
            }
        )
    return infos


def profile_info_for_event(plugin: Any, event: Any) -> Dict[str, Any]:
    context = getattr(plugin, "context", None)
    umo = ""
    try:
        umo = str(getattr(event, "unified_msg_origin", "") or "")
    except Exception:
        umo = ""
    profile_id = "default"
    profile_name = DEFAULT_PROFILE_NAME
    mgr = getattr(context, "astrbot_config_mgr", None) if context is not None else None
    if mgr is not None:
        try:
            info = mgr.get_conf_info(umo)
            if isinstance(info, dict):
                profile_id = str(info.get("id") or "default") or "default"
                profile_name = _profile_name(profile_id, info.get("name"))
        except Exception:
            pass
    cfg = None
    if context is not None:
        get_conf = getattr(context, "get_config", None)
        if callable(get_conf):
            try:
                cfg = get_conf(umo) if umo else get_conf()
            except TypeError:
                try:
                    cfg = get_conf()
                except Exception:
                    cfg = None
            except Exception:
                cfg = None
        if cfg is None and mgr is not None:
            try:
                cfg = (getattr(mgr, "confs", {}) or {}).get(profile_id)
            except Exception:
                cfg = None
    main, fallbacks = read_profile_models(cfg)
    return {
        "id": profile_id,
        "name": profile_name,
        "main": main,
        "fallbacks": fallbacks,
    }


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
        rotations = getattr(plugin, "rotations", None)
        if not isinstance(rotations, ProfileRotations):
            rotations = ProfileRotations()
            try:
                plugin.rotations = rotations
            except Exception:
                pass
        self.rotations: ProfileRotations = rotations
        self._last_sync = 0.0
        self.events: Deque[Dict[str, Any]] = deque(maxlen=EVENT_KEEP)

    # ── 设置与辅助 ────────────────────────────────────────────────
    def settings(self) -> Dict[str, Any]:
        return rotation_settings(getattr(self.plugin, "config", None))

    def note(self, kind: str, text: str, **extra: Any) -> None:
        entry: Dict[str, Any] = {"ts": time.time(), "kind": kind, "text": text}
        entry.update(extra)
        self.events.append(entry)

    def _default_provider_id(self) -> str:
        try:
            order = getattr(self.plugin.pool, "order", None) or []
            return str(order[0]) if order else ""
        except Exception:
            return ""

    def _persist_rotations(self) -> None:
        try:
            self.plugin.state.data["rotations"] = self.rotations.dump()
            self.plugin.state.save()
        except Exception:
            pass

    def _note_profile_diff(self, prof: Dict[str, Any], diff: Dict[str, Any]) -> None:
        name = prof.get("name") or prof.get("id") or "配置文件"
        added = list(diff.get("added") or [])
        removed = list(diff.get("removed") or [])
        if added:
            self.note(
                "add",
                f"{name}：+ " + ", ".join(added),
                profile_id=prof.get("id"),
                profile_name=name,
                ids=added,
            )
        if removed:
            self.note(
                "remove",
                f"{name}：- " + ", ".join(removed),
                profile_id=prof.get("id"),
                profile_name=name,
                ids=removed,
            )
        if diff.get("order_changed") and not added and not removed:
            self.note(
                "reorder",
                f"{name}：模型池跟随宿主配置",
                profile_id=prof.get("id"),
                profile_name=name,
                order=diff.get("order"),
            )

    # ── 巡检 ──────────────────────────────────────────────────────
    def sync(self, *, force: bool = False, now: Optional[float] = None) -> Dict[str, Any]:
        now = time.time() if now is None else now
        interval = getattr(self.plugin, "sync_interval", SYNC_INTERVAL)
        if not force and now - self._last_sync < interval:
            return {"skipped": True}
        try:
            providers = list(self.plugin.context.get_all_providers())
        except Exception:
            providers = []
        result = self.plugin.pool.sync(providers)
        default_id = self._default_provider_id()
        profiles = host_profiles(getattr(self.plugin, "context", None))
        state_profiles: Dict[str, Any] = {}
        for prof in profiles:
            diff = self.rotations.sync_profile(
                prof["id"],
                name=prof["name"],
                main=prof["main"],
                fallbacks=prof["fallbacks"],
                default_id=default_id,
            )
            state_profiles[prof["id"]] = {
                "name": prof["name"],
                "pool": diff.get("order") or [],
            }
            self._note_profile_diff(prof, diff)
        self._persist_rotations()
        self._last_sync = now
        if result.get("added") and not profiles:
            self.note("add", "+ " + ", ".join(result["added"]), ids=result["added"])
        if result.get("removed") and not profiles:
            self.note("remove", "- " + ", ".join(result["removed"]), ids=result["removed"])
        try:
            snap = self.plugin.ledger.snapshot()
            self.plugin.state.apply_sync(
                result, self.plugin.pool.snapshot(now=now), snap, now=now
            )
            if state_profiles:
                self.plugin.state.data["profiles"] = state_profiles
        except Exception:
            pass
        return result

    def _available(self, provider_id: str) -> bool:
        if provider_id not in self.plugin.pool.slots:
            return False
        try:
            fn = getattr(self.plugin.context, "get_provider_by_id", None)
            return fn is not None and fn(provider_id) is not None
        except Exception:
            return False

    def _ensure_profile(self, profile_id: str, prof: Dict[str, Any]) -> None:
        diff = self.rotations.sync_profile(
            profile_id,
            name=prof.get("name") or profile_id,
            main=prof.get("main", ""),
            fallbacks=prof.get("fallbacks") or [],
            default_id=self._default_provider_id(),
        )
        if diff.get("added") or diff.get("removed") or diff.get("order_changed"):
            self._note_profile_diff({"id": profile_id, "name": prof.get("name")}, diff)
            self._persist_rotations()

    # ── 选模型 ────────────────────────────────────────────────────
    async def on_event(self, event: Any) -> None:
        if not self.plugin.enabled:
            return
        now = time.time()
        interval = getattr(self.plugin, "sync_interval", SYNC_INTERVAL)
        if now - self._last_sync >= interval:
            self.sync(force=True, now=now)
        signals = event_signals(event)
        prof = profile_info_for_event(self.plugin, event)
        self._ensure_profile(prof["id"], prof)
        settings = self.settings()
        day_key = self.plugin.ledger.day_key(now)
        day_start = self.plugin.ledger.day_start(now)

        def _pick(value_now: float):
            return self.rotations.pick(
                prof["id"],
                catalog=self.plugin.pool,
                settings=settings,
                now=value_now,
                day_key=day_key,
                day_start=day_start,
                need_image=signals["need_image"],
                context_chars=signals["chars"],
            )

        pick: Optional[PickResult] = _pick(now)
        if pick is None:
            self.sync(force=True, now=now)
            _ensure_profile_retry(self, prof)
            pick = _pick(time.time())
        if pick is None:
            self.note("stale", "模型池里暂时没有可用模型，交回宿主默认", profile_id=prof["id"], profile_name=prof["name"])
            return
        if not self._available(pick.provider_id):
            self.sync(force=True, now=time.time())
            _ensure_profile_retry(self, prof)
            pick = _pick(time.time())
            if pick is None or not self._available(pick.provider_id):
                self.note("stale", "选中的模型已不存在，交回宿主默认", profile_id=prof["id"], profile_name=prof["name"])
                return
        event.set_extra("selected_provider", pick.provider_id)
        event.set_extra(
            PICK_KEY,
            {
                "provider_id": pick.provider_id,
                "model": pick.model,
                "at": now,
                "chars": signals["chars"],
                "profile_id": prof["id"],
                "profile_name": prof["name"],
            },
        )

    # ── 计数 ──────────────────────────────────────────────────────
    async def on_llm_request(self, event: Any, req: Any = None) -> None:
        if not self.plugin.enabled:
            return
        if event.get_extra(COUNT_KEY):
            return
        now = time.time()
        pick = event.get_extra(PICK_KEY)
        if isinstance(pick, dict) and pick.get("provider_id"):
            provider_id = str(pick["provider_id"])
            model = str(pick.get("model") or "")
            profile_id = str(pick.get("profile_id") or "")
            profile_name = str(pick.get("profile_name") or "")
        else:
            provider_id = str(event.get_extra("selected_provider") or "unmanaged")
            model = ""
            profile_id = ""
            profile_name = ""
        event.set_extra(COUNT_KEY, True)
        bot = bot_of(event)
        self.plugin.ledger.record_request(
            provider_id,
            model=model,
            bot=bot,
            profile_id=profile_id,
            profile_name=profile_name,
            now=now,
        )
        if profile_id and provider_id != "unmanaged":
            settings = self.settings()
            day_key = self.plugin.ledger.day_key(now)
            switched = self.rotations.record_request(
                profile_id,
                provider_id,
                settings=settings,
                day_key=day_key,
                now=now,
            )
            if switched:
                self.note(
                    "rotate",
                    f"{profile_name or profile_id}：按次满 {settings['count']} 次，切换下一个模型",
                    profile_id=profile_id,
                    profile_name=profile_name,
                )

    async def on_llm_response(self, event: Any, response: Any = None) -> None:
        if not self.plugin.enabled:
            return
        if event.get_extra(RESPONSE_KEY):
            return
        event.set_extra(RESPONSE_KEY, True)
        pick = event.get_extra(PICK_KEY)
        if not isinstance(pick, dict) or not pick.get("provider_id"):
            return
        now = time.time()
        provider_id = str(pick.get("provider_id"))
        model = str(pick.get("model") or "")
        profile_id = str(pick.get("profile_id") or "")
        profile_name = str(pick.get("profile_name") or "")
        bot = bot_of(event)
        role = str(getattr(response, "role", "") or "")
        is_error = role == "err"
        tokens = 0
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
                profile_id=profile_id,
                profile_name=profile_name,
                now=now,
            )
        elif not is_error and not event.get_extra(EST_KEY):
            chars = int(pick.get("chars") or 0)
            tokens = self.plugin.ledger.record_estimate(
                provider_id,
                chars=chars,
                model=model,
                bot=bot,
                profile_id=profile_id,
                profile_name=profile_name,
                now=now,
            )
            event.set_extra(EST_KEY, True)
        if tokens and profile_id and not is_error:
            settings = self.settings()
            day_key = self.plugin.ledger.day_key(now)
            switched = self.rotations.record_tokens(
                profile_id,
                provider_id,
                tokens,
                settings=settings,
                day_key=day_key,
                now=now,
            )
            if switched:
                self.note(
                    "rotate",
                    f"{profile_name or profile_id}：按 Token 达到阈值，切换下一个模型",
                    profile_id=profile_id,
                    profile_name=profile_name,
                )

        if is_error:
            text = _response_text(response) or "error"
            self.plugin.ledger.record_failure(
                provider_id,
                model=model,
                bot=bot,
                profile_id=profile_id,
                profile_name=profile_name,
                now=now,
            )
            self.plugin.pool.record_failure(
                provider_id,
                reason=text,
                quota_guard=getattr(self.plugin, "quota_guard", True),
                now=now,
            )
            self.note(
                "failure",
                f"{(profile_name + ' · ') if profile_name else ''}{(model or provider_id)}: {text[:120]}",
                profile_id=profile_id,
                profile_name=profile_name,
            )
        else:
            self.plugin.pool.record_success(provider_id, now=now)

    async def on_agent_done(self, event: Any, run_context: Any = None, response: Any = None) -> None:
        """AstrBot 4.30+ 的 role=err 不走 OnLLMResponseEvent，只在这里补记失败。"""
        if not self.plugin.enabled:
            return
        if str(getattr(response, "role", "") or "") != "err":
            return
        if event.get_extra(RESPONSE_KEY):
            return
        await self.on_llm_response(event, response)

    # ── 面板用：所有配置文件的轮换现状 ────────────────────────────
    def profiles_snapshot(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        now = time.time() if now is None else now
        settings = self.settings()
        day_key = self.plugin.ledger.day_key(now)
        day_start = self.plugin.ledger.day_start(now)
        default_id = self._default_provider_id()
        out: List[Dict[str, Any]] = []
        for prof in host_profiles(getattr(self.plugin, "context", None)):
            self.rotations.sync_profile(
                prof["id"],
                name=prof["name"],
                main=prof["main"],
                fallbacks=prof["fallbacks"],
                default_id=default_id,
            )
            desc = self.rotations.describe(
                prof["id"],
                catalog=self.plugin.pool,
                settings=settings,
                now=now,
                day_key=day_key,
                day_start=day_start,
            )
            if desc is not None:
                desc["name"] = prof["name"]
                out.append(desc)
        return out


def _ensure_profile_retry(router: Router, prof: Dict[str, Any]) -> None:
    try:
        router._ensure_profile(prof["id"], prof)
    except Exception:
        pass
