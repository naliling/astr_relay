"""只读面板：数据全部来自轮换状态 / 账本 / 宿主模型目录，没有任何写入口。

导出接口（GET /panel/export）返回真正的 CSV 文件（text/csv + Content-Disposition attachment），
包含全局汇总、配置文件汇总、配置文件 × 模型、配置文件 × Bot × 模型与全局模型五类记录。
"""

from __future__ import annotations

import csv
import io
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from . import __version__
from .policy import rotation_settings

try:  # 4.27.5 起有这一层；老宿主上只注册、返回原始 dict
    from astrbot.api.web import json_response as _json_response
except Exception:
    _json_response = None

try:
    from astrbot.api.web import stream_response as _stream_response
except Exception:
    _stream_response = None

try:
    from starlette.responses import Response as _StarletteResponse
except Exception:
    _StarletteResponse = None


CSV_COLUMNS: List[str] = [
    "记录类型",
    "日期",
    "配置文件ID",
    "配置文件名称",
    "Bot",
    "模型名称",
    "Provider ID",
    "角色",
    "是否在池中",
    "是否当前接力",
    "调用次数",
    "输入未缓存Token",
    "输入缓存Token",
    "输出Token",
    "精确Token合计",
    "估算Token",
    "失败次数",
    "冷却剩余秒",
]

CSV_MEDIA_TYPE = "text/csv; charset=utf-8"


class _RawResponse:
    """没有 starlette / astrbot.api.web 时的测试与兜底响应对象。"""

    status_code = 200

    def __init__(self, content: bytes, media_type: str, headers: Dict[str, str]) -> None:
        self.body = content
        self.media_type = media_type
        self.headers = dict(headers)
        self.text = content.decode("utf-8")


def _cell(value: Any) -> str:
    """把值转成 CSV 单元格；防止 Excel 公式注入。"""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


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
        in_other = _int(led.get("in_other", 0))
        in_cached = _int(led.get("in_cached", 0))
        out = _int(led.get("out", 0))
        measured = led.get("measured_tokens")
        if measured is None:
            measured = in_other + in_cached + out
        return {
            "requests": _int(led.get("requests", 0)),
            "in_other": in_other,
            "in_cached": in_cached,
            "out": out,
            "measured_tokens": _int(measured),
            "est_tokens": _int(led.get("est_tokens", 0)),
            "failures": _int(led.get("failures", 0)),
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
                        "cooldown_remaining": _int(row.get("cooldown_remaining", 0)),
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
                        "cooldown_remaining": _int(row.get("cooldown_remaining", 0)),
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
                    "requests": _int(led.get("requests", 0)),
                    "measured_tokens": _int(led.get("measured_tokens", 0)),
                    "est_tokens": _int(led.get("est_tokens", 0)),
                    "failures": _int(led.get("failures", 0)),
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
                    "requests": _int(led.get("requests", 0)),
                    "in_other": _int(led.get("in_other", 0)),
                    "in_cached": _int(led.get("in_cached", 0)),
                    "out": _int(led.get("out", 0)),
                    "measured_tokens": _int(led.get("measured_tokens", 0)),
                    "est_tokens": _int(led.get("est_tokens", 0)),
                    "ledger_failures": _int(led.get("failures", 0)),
                    "delta_requests": _int((delta or {}).get("requests", 0)),
                    "delta_tokens": _int((delta or {}).get("measured_tokens", 0)),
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
                    "requests": _int(led.get("requests", 0)),
                    "in_other": _int(led.get("in_other", 0)),
                    "in_cached": _int(led.get("in_cached", 0)),
                    "out": _int(led.get("out", 0)),
                    "measured_tokens": _int(led.get("measured_tokens", 0)),
                    "est_tokens": _int(led.get("est_tokens", 0)),
                    "ledger_failures": _int(led.get("failures", 0)),
                    "delta_requests": _int((delta or {}).get("requests", 0)),
                    "delta_tokens": _int((delta or {}).get("measured_tokens", 0)),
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
                "requests": _int(ledger.get("total_requests", 0)),
                "measured_tokens": _int(ledger.get("total_tokens", 0)),
                "est_tokens": _int(ledger.get("total_est_tokens", 0)),
                "failures": _int(ledger.get("total_failures", 0)),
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

    # ── CSV 导出 ──────────────────────────────────────────────────
    @staticmethod
    def _csv_row(
        kind: str,
        day: str,
        *,
        profile_id: Any = "",
        profile_name: Any = "",
        bot: Any = "",
        model: Any = "",
        provider_id: Any = "",
        role: Any = "",
        in_pool: Any = "",
        is_current: Any = "",
        requests: Any = 0,
        in_other: Any = 0,
        in_cached: Any = 0,
        out: Any = 0,
        measured: Any = None,
        est: Any = 0,
        failures: Any = 0,
        cooldown: Any = 0,
    ) -> List[str]:
        in_other, in_cached, out = _int(in_other), _int(in_cached), _int(out)
        if measured is None:
            measured = in_other + in_cached + out
        return [
            _cell(kind),
            _cell(day),
            _cell(profile_id),
            _cell(profile_name),
            _cell(bot),
            _cell(model),
            _cell(provider_id),
            _cell(role),
            _cell(in_pool),
            _cell(is_current),
            _cell(_int(requests)),
            _cell(in_other),
            _cell(in_cached),
            _cell(out),
            _cell(_int(measured)),
            _cell(_int(est)),
            _cell(_int(failures)),
            _cell(_int(cooldown)),
        ]

    def csv_bytes(self, payload: Optional[Dict[str, Any]] = None) -> bytes:
        payload = payload if payload is not None else self.payload()
        day = str(payload.get("day") or "")
        buf = io.StringIO(newline="")
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow(CSV_COLUMNS)

        models = payload.get("models") or []
        profiles = payload.get("profiles") or []
        totals = payload.get("totals") or {}

        def sum_key(rows: List[Dict[str, Any]], key: str) -> int:
            return sum(_int(r.get(key, 0)) for r in rows)

        # 1) 全局汇总
        writer.writerow(
            self._csv_row(
                "全局汇总",
                day,
                requests=totals.get("requests", 0),
                in_other=sum_key(models, "in_other"),
                in_cached=sum_key(models, "in_cached"),
                out=sum_key(models, "out"),
                measured=totals.get("measured_tokens", 0),
                est=totals.get("est_tokens", 0),
                failures=totals.get("failures", 0),
            )
        )

        # 2) 配置文件汇总 + 配置文件 × 模型 + 配置文件 × Bot × 模型
        for p in profiles:
            p_models = p.get("models") or []
            writer.writerow(
                self._csv_row(
                    "配置文件汇总",
                    day,
                    profile_id=p.get("profile_id", ""),
                    profile_name=p.get("name", ""),
                    requests=p.get("requests", 0),
                    in_other=sum_key(p_models, "in_other"),
                    in_cached=sum_key(p_models, "in_cached"),
                    out=sum_key(p_models, "out"),
                    measured=p.get("measured_tokens", 0),
                    est=p.get("est_tokens", 0),
                    failures=p.get("failures", 0),
                )
            )
            for m in p_models:
                writer.writerow(
                    self._csv_row(
                        "配置文件模型",
                        day,
                        profile_id=p.get("profile_id", ""),
                        profile_name=p.get("name", ""),
                        model=m.get("model", ""),
                        provider_id=m.get("provider_id", ""),
                        role=m.get("role", ""),
                        in_pool="是" if m.get("in_pool") else "否",
                        is_current="是" if m.get("is_current") else "否",
                        requests=m.get("requests", 0),
                        in_other=m.get("in_other", 0),
                        in_cached=m.get("in_cached", 0),
                        out=m.get("out", 0),
                        measured=m.get("measured_tokens", 0),
                        est=m.get("est_tokens", 0),
                        failures=m.get("failures", 0),
                        cooldown=m.get("cooldown_remaining", 0),
                    )
                )
            for b in p.get("bots") or []:
                for m in b.get("models") or []:
                    writer.writerow(
                        self._csv_row(
                            "配置文件Bot模型",
                            day,
                            profile_id=p.get("profile_id", ""),
                            profile_name=p.get("name", ""),
                            bot=b.get("bot", ""),
                            model=m.get("model", ""),
                            provider_id=m.get("provider_id", ""),
                            requests=m.get("requests", 0),
                            in_other=m.get("in_other", 0),
                            in_cached=m.get("in_cached", 0),
                            out=m.get("out", 0),
                            measured=m.get("measured_tokens", 0),
                            est=m.get("est_tokens", 0),
                            failures=m.get("failures", 0),
                        )
                    )

        # 3) 全局模型（宿主目录里的全部 chat 模型 + 账本里出现过的模型）
        for m in models:
            writer.writerow(
                self._csv_row(
                    "全局模型",
                    day,
                    model=m.get("model", ""),
                    provider_id=m.get("provider_id", ""),
                    in_pool="是" if m.get("in_pool", True) else "否",
                    requests=m.get("requests", 0),
                    in_other=m.get("in_other", 0),
                    in_cached=m.get("in_cached", 0),
                    out=m.get("out", 0),
                    measured=m.get("measured_tokens", 0),
                    est=m.get("est_tokens", 0),
                    failures=m.get("ledger_failures", m.get("failures", 0)),
                    cooldown=m.get("cooldown_remaining", 0),
                )
            )

        return ("\ufeff" + buf.getvalue()).encode("utf-8")

    @staticmethod
    def csv_filename(payload: Optional[Dict[str, Any]] = None) -> str:
        day = str((payload or {}).get("day") or "")
        safe = re.sub(r"[^0-9A-Za-z_-]", "", day)[:24] or "today"
        return f"astr-relay-{safe}.csv"

    def export_response(self) -> Any:
        payload = self.payload()
        data = self.csv_bytes(payload)
        filename = self.csv_filename(payload)
        headers = {
            "Content-Type": CSV_MEDIA_TYPE,
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        }
        if _stream_response is not None:
            return _stream_response([data], content_type=CSV_MEDIA_TYPE, headers=headers)
        if _StarletteResponse is not None:
            return _StarletteResponse(content=data, media_type=CSV_MEDIA_TYPE, headers=headers)
        return _RawResponse(data, CSV_MEDIA_TYPE, headers)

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
        return self.export_response()
