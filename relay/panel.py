"""只读面板：数据全部来自轮换状态 / 账本 / 宿主模型目录，没有任何写入口。"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple

from . import __version__
from .policy import rotation_settings
from . import policy as _policy

try:  # 4.27.5 起有这一层；老宿主上只注册、返回原始 dict
    from astrbot.api.web import json_response as _json_response
except Exception:
    _json_response = None


class PanelApi:
    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin

    def routes(self) -> List[Tuple[str, str]]:
        return [
            ("overview", "GET"),
            ("events", "GET"),
            ("export", "GET"),
        ]

    def register(self, context: Any) -> List[str]:
        register = getattr(context, "register_web_api", None)
        if not callable(register):
            return []
        done: List[str] = []
        for sub, method in self.routes():
            handler = getattr(self, "h_" + sub, None)
            if handler is None:
                continue
            route = f"{self.plugin.plugin_name}/panel/{sub}"
            try:
                register(route, handler, [method], f"astr接力面板: {sub}")
                done.append(sub)
            except Exception:
                continue
        return done

    @staticmethod
    def _respond(payload: Any) -> Any:
        if _json_response is not None:
            try:
                return _json_response(payload)
            except TypeError:
                return _json_response(payload, status_code=200)
        return payload

    def _config_payload(self) -> Dict[str, Any]:
        plugin = self.plugin
        settings = rotation_settings(getattr(plugin, "config", None))
        return {
            "enable": bool(getattr(plugin, "enabled", True)),
            "day_reset_hour": getattr(plugin.ledger, "reset_hour", 0),
            "quota_guard": bool(getattr(plugin, "quota_guard", True)),
            "rotate_mode": settings["mode"],
            "rotate_count": settings["count"],
            "rotate_tokens": settings["tokens"],
            "rotate_minutes": settings["minutes"],
            "rotate_days": settings["days"],
        }

    @staticmethod
    def _model_row(provider_id: str, led: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        led = led or {}
        return {
            "requests": int(led.get("requests", 0)),
            "in_other": int(led.get("in_other", 0)),
            "in_cached": int(led.get("in_cached", 0)),
            "out": int(led.get("out", 0)),
            "measured_tokens": int(led.get("measured_tokens", 0)),
            "est_tokens": int(led.get("est_tokens", 0)),
            "failures": int(led.get("failures", 0)),
        }

    def _profile_payloads(self, ledger_snap: Dict[str, Any], now: float) -> List[Dict[str, Any]]:
        plugin = self.plugin
        router = getattr(plugin, "router", None)
        catalog_rows = plugin.pool.snapshot(now=now)
        catalog_by = {row["provider_id"]: row for row in catalog_rows}
        ledger_profiles = {
            p.get("profile_id", ""): p for p in ledger_snap.get("profiles") or []
        }

        described: List[Dict[str, Any]] = []
        try:
            if router is not None and hasattr(router, "profiles_snapshot"):
                described = router.profiles_snapshot(now=now)
        except Exception:
            described = []
        by_id = {d.get("profile_id"): d for d in described}
        order = [d.get("profile_id") for d in described]
        for pid in ledger_profiles:
            if pid not in by_id:
                order.append(pid)

        profiles: List[Dict[str, Any]] = []
        for pid in order:
            desc = by_id.get(pid) or {}
            led = ledger_profiles.get(pid) or {}
            led_models = {m["provider_id"]: m for m in (led.get("models") or [])}
            pool_ids = list(desc.get("pool") or [])
            pool_meta = {r["provider_id"]: r for r in (desc.get("pool_rows") or [])}
            models: List[Dict[str, Any]] = []
            seen = set()
            for model_id in pool_ids:
                seen.add(model_id)
                row = catalog_by.get(model_id) or {}
                pm = pool_meta.get(model_id) or {}
                led_row = led_models.get(model_id)
                models.append(
                    {
                        "provider_id": model_id,
                        "model": pm.get("model") or row.get("model") or (led_row or {}).get("model") or "",
                        "role": pm.get("role", ""),
                        "in_pool": True,
                        "is_current": bool(desc.get("current_provider_id") == model_id),
                        "cooldown_remaining": int(row.get("cooldown_remaining", 0) or 0),
                        **self._model_row(model_id, led_row),
                    }
                )
            for model_id, led_row in led_models.items():
                if model_id in seen:
                    continue
                row = catalog_by.get(model_id) or {}
                models.append(
                    {
                        "provider_id": model_id,
                        "model": row.get("model") or led_row.get("model") or "",
                        "role": "",
                        "in_pool": False,
                        "is_current": False,
                        "cooldown_remaining": int(row.get("cooldown_remaining", 0) or 0),
                        **self._model_row(model_id, led_row),
                    }
                )
            models.sort(
                key=lambda r: (0 if r.get("role") == "主模型" else 1 if r.get("role") == "回退第一个" else 2),
                 reverse=False,
            )

            bots_out: List[Dict[str, Any]] = []
            for bot_name, bot_data in (led.get("bots") or {}).items():
                bmodels = []
                for model_id, brow in ((bot_data or {}).get("models") or {}).items():
                    bmodels.append({"provider_id": model_id, "model": brow.get("model", ""), **self._model_row(model_id, brow)})
                bots_out.append(
                    {
                        "bot": bot_name,
                        "requests": sum(m["requests"] for m in bmodels),
                        "measured_tokens": sum(m["measured_tokens"] for m in bmodels),
                        "est_tokens": sum(m["est_tokens"] for m in bmodels),
                        "failures": sum(m["failures"] for m in bmodels),
                        "models": bmodels,
                    }
                )
            bots_out.sort(key=lambda b: b["bot"])

            profiles.append(
                {
                    "profile_id": pid or "",
                    "name": desc.get("name") or led.get("name") or (pid or "未记录配置文件（旧数据）"),
                    "main": desc.get("main", ""),
                    "fallback": desc.get("fallback", ""),
                    "pool": pool_ids,
                    "mode": desc.get("mode", ""),
                    "mode_label": desc.get("mode_label", ""),
                    "current_provider_id": desc.get("current_provider_id", ""),
                    "current_model": desc.get("current_model", ""),
                    "remaining_requests": desc.get("remaining_requests"),
                    "remaining_tokens": desc.get("remaining_tokens"),
                    "next_switch_seconds": desc.get("next_switch_seconds"),
                    "used_in_block": desc.get("used_in_block", 0),
                    "requests": int(led.get("requests", 0)),
                    "measured_tokens": int(led.get("measured_tokens", 0)),
                    "est_tokens": int(led.get("est_tokens", 0)),
                    "failures": int(led.get("failures", 0)),
                    "models": models,
                    "bots": bots_out,
                }
            )
        return profiles

    # ── 数据 ──────────────────────────────────────────────────────
    def payload(self) -> Dict[str, Any]:
        plugin = self.plugin
        now = time.time()
        ledger = plugin.ledger.snapshot(now=now)
        catalog_rows = plugin.pool.snapshot(now=now)
        catalog_by = {row["provider_id"]: row for row in catalog_rows}
        ledger_by = {row["provider_id"]: row for row in ledger.get("models") or []}
        deltas = plugin.state.data.get("last_delta") or {}

        models: List[Dict[str, Any]] = []
        seen = set()
        for row in catalog_rows:
            pid = row["provider_id"]
            seen.add(pid)
            led = ledger_by.get(pid) or {}
            delta = deltas.get(pid) or {}
            models.append(
                {
                    **row,
                    "requests": int(led.get("requests", 0)),
                    "in_other": int(led.get("in_other", 0)),
                    "in_cached": int(led.get("in_cached", 0)),
                    "out": int(led.get("out", 0)),
                    "measured_tokens": int(led.get("measured_tokens", 0)),
                    "est_tokens": int(led.get("est_tokens", 0)),
                    "ledger_failures": int(led.get("failures", 0)),
                    "delta_requests": int((delta or {}).get("requests", 0)),
                    "delta_tokens": int((delta or {}).get("measured_tokens", 0)),
                    "in_pool": True,
                }
            )
        for pid, led in ledger_by.items():
            if pid in seen:
                continue
            delta = deltas.get(pid) or {}
            models.append(
                {
                    "provider_id": pid,
                    "model": led.get("model", ""),
                    "adapter": "",
                    "enabled": False,
                    "supports_image": False,
                    "context_limit": 0,
                    "failures": 0,
                    "cooldown_remaining": 0,
                    "last_error": "",
                    "requests": int(led.get("requests", 0)),
                    "in_other": int(led.get("in_other", 0)),
                    "in_cached": int(led.get("in_cached", 0)),
                    "out": int(led.get("out", 0)),
                    "measured_tokens": int(led.get("measured_tokens", 0)),
                    "est_tokens": int(led.get("est_tokens", 0)),
                    "ledger_failures": int(led.get("failures", 0)),
                    "delta_requests": int((delta or {}).get("requests", 0)),
                    "delta_tokens": int((delta or {}).get("measured_tokens", 0)),
                    "in_pool": False,
                }
            )

        profiles = self._profile_payloads(ledger, now)

        return {
            "version": __version__,
            "enabled": bool(getattr(plugin, "enabled", True)),
            "day": ledger.get("day", ""),
            "server_time": now,
            "last_sync": getattr(getattr(plugin, "router", None), "_last_sync", 0.0),
            "sync_interval": getattr(plugin, "sync_interval", 600.0),
            "totals": {
                "requests": ledger.get("total_requests", 0),
                "measured_tokens": ledger.get("total_tokens", 0),
                "est_tokens": ledger.get("total_est_tokens", 0),
                "failures": ledger.get("total_failures", 0),
                "models_total": len(catalog_rows),
                "profiles_total": len(profiles),
            },
            "counters": plugin.state.data.get("counters") or {},
            "models": models,
            "profiles": profiles,
            "events": list(getattr(getattr(plugin, "router", None), "events", []))[-80:],
            "changes": plugin.state.tail_changes(40),
            "bots": ledger.get("bots") or {},
            "config": self._config_payload(),
        }

    # ── handlers ──────────────────────────────────────────────────
    async def h_overview(self, *args: Any, **kwargs: Any) -> Any:
        return self._respond(self.payload())

    async def h_events(self, *args: Any, **kwargs: Any) -> Any:
        return self._respond(
            {
                "events": list(getattr(getattr(self.plugin, "router", None), "events", []))[-200:],
                "changes": self.plugin.state.tail_changes(200),
            }
        )

    async def h_export(self, *args: Any, **kwargs: Any) -> Any:
        return self._respond(self.payload())
