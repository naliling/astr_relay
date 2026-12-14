"""只读面板：数据全部来自池子 / 账本 / 基线与流水，没有任何写入口。"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Tuple

from . import __version__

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

    # ── 数据 ──────────────────────────────────────────────────────
    def payload(self) -> Dict[str, Any]:
        plugin = self.plugin
        now = time.time()
        ledger = plugin.ledger.snapshot()
        pool_rows = plugin.pool.snapshot(now=now)
        ledger_by = {row["provider_id"]: row for row in ledger.get("models") or []}
        deltas = plugin.state.data.get("last_delta") or {}

        models: List[Dict[str, Any]] = []
        seen = set()
        for row in pool_rows:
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
                    "target_share": 0.0,
                    "actual_share": 0.0,
                    "used_tokens": 0,
                    "used_requests": 0,
                    "failures": 0,
                    "degraded": 0.0,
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

        return {
            "version": __version__,
            "enabled": bool(plugin.enabled),
            "day": ledger.get("day", ""),
            "server_time": now,
            "last_sync": plugin.router._last_sync,
            "sync_interval": plugin.sync_interval,
            "totals": {
                "requests": ledger.get("total_requests", 0),
                "measured_tokens": ledger.get("total_tokens", 0),
                "est_tokens": ledger.get("total_est_tokens", 0),
                "failures": ledger.get("total_failures", 0),
                "models_total": int((plugin.state.data.get("counters") or {}).get("models_total", len(pool_rows))),
            },
            "counters": plugin.state.data.get("counters") or {},
            "models": models,
            "events": list(plugin.router.events)[-80:],
            "changes": plugin.state.tail_changes(40),
            "bots": ledger.get("bots") or {},
            "config": {
                "enable": plugin.enabled,
                "day_reset_hour": plugin.ledger.reset_hour,
                "quota_guard": plugin.quota_guard,
            },
        }

    # ── handlers ──────────────────────────────────────────────────
    async def h_overview(self, *args: Any, **kwargs: Any) -> Any:
        return self._respond(self.payload())

    async def h_events(self, *args: Any, **kwargs: Any) -> Any:
        return self._respond(
            {
                "events": list(self.plugin.router.events)[-200:],
                "changes": self.plugin.state.tail_changes(200),
            }
        )

    async def h_export(self, *args: Any, **kwargs: Any) -> Any:
        return self._respond(self.payload())
