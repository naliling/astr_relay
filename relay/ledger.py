"""按“配置文件 × bot × 对话模型”记账。

口径：请求数、输入未缓存 / 缓存 token、输出 token、失败数按模型分桶；
同时维护全局模型汇总（兼容旧版）、全局按 bot 分栏、以及按配置文件分栏
（profile_id -> name/models/bots）。跨天按 reset_hour 切；
估算 token 单独一列，不混进实测。宿主 provider_stats / chat_request_stats 只读
用于启动补账，按持久化活跃水位只补离线期间的今日数据，重复重启不重复计。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional

LEDGER_DIR = "ledger"
KEEP_DAYS = 30

EMPTY_ROW = {
    "requests": 0,
    "in_other": 0,
    "in_cached": 0,
    "out": 0,
    "est_tokens": 0,
    "failures": 0,
}
FAIL_STATUS = ("error", "failed", "fail", "aborted")


class Ledger:
    """一个自然日（按 reset_hour 切）一张账，按配置文件 / 模型 / bot 分桶。"""

    def __init__(
        self,
        root: Path,
        *,
        reset_hour: int = 0,
        keep_days: int = KEEP_DAYS,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.root = Path(root) / LEDGER_DIR
        self.reset_hour = int(reset_hour) % 24
        self.keep_days = max(1, int(keep_days))
        self._clock = clock or time.time
        self._day = ""
        self._data: Dict[str, Any] = {}
        self.started_at = 0.0
        self._backfill_floor = 0.0
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass

    # ── 时间 ──────────────────────────────────────────────────────
    def day_start(self, ts: Optional[float] = None) -> float:
        ts = self._clock() if ts is None else ts
        lt = time.localtime(ts)
        base = time.mktime(
            (lt.tm_year, lt.tm_mon, lt.tm_mday, self.reset_hour, 0, 0, 0, 0, -1)
        )
        if ts < base:
            base -= 86400.0
        return base

    def day_key(self, ts: Optional[float] = None) -> str:
        return time.strftime("%Y-%m-%d", time.localtime(self.day_start(ts)))

    @staticmethod
    def _data_has_accounting(data: Dict[str, Any]) -> bool:
        def row_used(row: Any) -> bool:
            return isinstance(row, dict) and any(
                int(row.get(k, 0) or 0) > 0
                for k in ("requests", "in_other", "in_cached", "out", "est_tokens", "failures")
            )
        if any(row_used(row) for row in (data.get("models") or {}).values()):
            return True
        for bot in (data.get("bots") or {}).values():
            if isinstance(bot, dict) and any(
                row_used(row) for row in (bot.get("models") or {}).values()
            ):
                return True
        for profile in (data.get("profiles") or {}).values():
            if not isinstance(profile, dict):
                continue
            if any(row_used(row) for row in (profile.get("models") or {}).values()):
                return True
            for bot in (profile.get("bots") or {}).values():
                if isinstance(bot, dict) and any(
                    row_used(row) for row in (bot.get("models") or {}).values()
                ):
                    return True
        return False

    def begin(self, now: Optional[float] = None) -> str:
        """插件启动或日切时调用：载入当日账，返回日键。"""
        now = self._clock() if now is None else now
        if not self.started_at:
            self.started_at = now
        day = self.day_key(now)
        data = self._load(day)
        try:
            watermark = float(data.get("watermark") or 0.0)
        except Exception:
            watermark = 0.0
        if watermark > 0:
            self._backfill_floor = watermark
        elif self._data_has_accounting(data):
            # v1.1.2 及更早的账本没有水位，无法分辨哪些行已实时记过；本次跳过补账避免重复。
            self._backfill_floor = self.started_at
        else:
            self._backfill_floor = 0.0
        return day

    # ── 载入 ──────────────────────────────────────────────────────
    def _path(self, day: str) -> Path:
        return self.root / (day + ".json")

    def _load(self, day: str) -> Dict[str, Any]:
        data: Dict[str, Any] = {}
        try:
            with self._path(day).open("r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
        data.setdefault("day", day)
        data.setdefault("reset_hour", self.reset_hour)
        if not isinstance(data.get("models"), dict):
            data["models"] = {}
        if not isinstance(data.get("bots"), dict):
            data["bots"] = {}
        if not isinstance(data.get("profiles"), dict):
            data["profiles"] = {}
        self._day = day
        self._data = data
        return data

    def _bucket(self, day: Optional[str] = None) -> Dict[str, Any]:
        day = day or self.day_key()
        if day != self._day:
            self._load(day)
        return self._data

    @staticmethod
    def _ensure(container: Dict[str, Any], key: str, model: str = "") -> Dict[str, Any]:
        row = container.get(key)
        if row is None:
            row = {"model": model, **EMPTY_ROW}
            container[key] = row
        elif model and not row.get("model"):
            row["model"] = model
        return row

    def _model(self, provider_id: str, model: str, day: Optional[str] = None) -> Dict[str, Any]:
        bucket = self._bucket(day)
        return self._ensure(bucket["models"], provider_id, model)

    def _bot_model(self, bot: str, provider_id: str, model: str, day: Optional[str] = None) -> Dict[str, Any]:
        bucket = self._bucket(day)
        bot_bucket = bucket["bots"].setdefault(bot, {"models": {}})
        if not isinstance(bot_bucket.get("models"), dict):
            bot_bucket["models"] = {}
        return self._ensure(bot_bucket["models"], provider_id, model)

    def _profile_bucket(
        self, profile_id: str, profile_name: str, day: Optional[str] = None
    ) -> Dict[str, Any]:
        bucket = self._bucket(day)
        entry = bucket["profiles"].setdefault(
            profile_id,
            {"name": profile_name or profile_id, "models": {}, "bots": {}},
        )
        if not isinstance(entry.get("models"), dict):
            entry["models"] = {}
        if not isinstance(entry.get("bots"), dict):
            entry["bots"] = {}
        if profile_name:
            entry["name"] = profile_name
        return entry

    def _profile_model(
        self, profile_id: str, profile_name: str, provider_id: str, model: str, day=None
    ) -> Dict[str, Any]:
        entry = self._profile_bucket(profile_id, profile_name, day)
        return self._ensure(entry["models"], provider_id, model)

    def _profile_bot_model(
        self,
        profile_id: str,
        profile_name: str,
        bot: str,
        provider_id: str,
        model: str,
        day=None,
    ) -> Dict[str, Any]:
        entry = self._profile_bucket(profile_id, profile_name, day)
        bot_bucket = entry["bots"].setdefault(bot, {"models": {}})
        if not isinstance(bot_bucket.get("models"), dict):
            bot_bucket["models"] = {}
        return self._ensure(bot_bucket["models"], provider_id, model)

    @staticmethod
    def _add(row: Dict[str, Any], key: str, value: int) -> None:
        row[key] = int(row.get(key, 0)) + max(0, int(value))

    # ── 记账 ──────────────────────────────────────────────────────
    def record_request(
        self,
        provider_id: str,
        *,
        model: str = "",
        bot: str = "",
        profile_id: str = "",
        profile_name: str = "",
        now: Optional[float] = None,
    ) -> None:
        day = self.day_key(now)
        self._add(self._model(provider_id, model, day), "requests", 1)
        if bot:
            self._add(self._bot_model(bot, provider_id, model, day), "requests", 1)
        if profile_id:
            self._add(
                self._profile_model(profile_id, profile_name, provider_id, model, day),
                "requests",
                1,
            )
            if bot:
                self._add(
                    self._profile_bot_model(
                        profile_id, profile_name, bot, provider_id, model, day
                    ),
                    "requests",
                    1,
                )
        self._advance_watermark(now)
        self._flush()

    def record_usage(
        self,
        provider_id: str,
        *,
        input_other: int = 0,
        input_cached: int = 0,
        output: int = 0,
        model: str = "",
        bot: str = "",
        profile_id: str = "",
        profile_name: str = "",
        now: Optional[float] = None,
    ) -> int:
        day = self.day_key(now)
        targets = [self._model(provider_id, model, day)]
        if bot:
            targets.append(self._bot_model(bot, provider_id, model, day))
        if profile_id:
            targets.append(
                self._profile_model(profile_id, profile_name, provider_id, model, day)
            )
            if bot:
                targets.append(
                    self._profile_bot_model(
                        profile_id, profile_name, bot, provider_id, model, day
                    )
                )
        for row in targets:
            self._add(row, "in_other", input_other)
            self._add(row, "in_cached", input_cached)
            self._add(row, "out", output)
        self._advance_watermark(now)
        self._flush()
        return int(input_other) + int(input_cached) + int(output)

    def record_estimate(
        self,
        provider_id: str,
        *,
        chars: int,
        model: str = "",
        bot: str = "",
        profile_id: str = "",
        profile_name: str = "",
        now: Optional[float] = None,
    ) -> int:
        """模型不透传 usage 时的估算，单独一列，绝不混进实测总数。"""
        tokens = max(0, int(chars) // 3)
        if tokens <= 0:
            return 0
        day = self.day_key(now)
        targets = [self._model(provider_id, model, day)]
        if bot:
            targets.append(self._bot_model(bot, provider_id, model, day))
        if profile_id:
            targets.append(
                self._profile_model(profile_id, profile_name, provider_id, model, day)
            )
            if bot:
                targets.append(
                    self._profile_bot_model(
                        profile_id, profile_name, bot, provider_id, model, day
                    )
                )
        for row in targets:
            self._add(row, "est_tokens", tokens)
        self._advance_watermark(now)
        self._flush()
        return tokens

    def record_failure(
        self,
        provider_id: str,
        *,
        model: str = "",
        bot: str = "",
        profile_id: str = "",
        profile_name: str = "",
        now: Optional[float] = None,
    ) -> None:
        day = self.day_key(now)
        targets = [self._model(provider_id, model, day)]
        if bot:
            targets.append(self._bot_model(bot, provider_id, model, day))
        if profile_id:
            targets.append(
                self._profile_model(profile_id, profile_name, provider_id, model, day)
            )
            if bot:
                targets.append(
                    self._profile_bot_model(
                        profile_id, profile_name, bot, provider_id, model, day
                    )
                )
        for row in targets:
            self._add(row, "failures", 1)
        self._advance_watermark(now)
        self._flush()

    def _advance_watermark(self, now: Optional[float]) -> None:
        if not self._day:
            return
        ts = self._clock() if now is None else float(now)
        try:
            current = float(self._data.get("watermark") or 0.0)
        except Exception:
            current = 0.0
        if ts > current:
            self._data["watermark"] = ts

    # ── 补账 ──────────────────────────────────────────────────────
    @staticmethod
    def _is_failure(status: Any) -> bool:
        text = str(status or "").strip().lower()
        if not text:
            return False
        return text in FAIL_STATUS or text not in ("completed", "success", "ok", "done", "finished")

    def backfill(self, rows: Iterable[Dict[str, Any]], *, now: Optional[float] = None) -> int:
        """并入宿主记录里离线期间（水位之后、本次启动之前）的今日数据；只读宿主表。"""
        now = self._clock() if now is None else now
        day = self.day_key(now)
        self._bucket(day)
        cutoff = self.started_at or now
        floor = min(self._backfill_floor or 0.0, cutoff)
        merged = 0
        for item in rows:
            provider_id = str(item.get("provider_id") or "")
            if not provider_id:
                continue
            try:
                created = float(item.get("created_at") or 0.0)
            except Exception:
                created = 0.0
            if created and created >= cutoff:
                continue
            if floor > 0 and (not created or created <= floor):
                continue
            model = str(item.get("model") or "")
            bot = str(item.get("bot") or "")
            profile_id = str(item.get("profile_id") or "")
            profile_name = str(item.get("profile_name") or "")
            io = int(item.get("in_other", 0) or 0)
            ic = int(item.get("in_cached", 0) or 0)
            out = int(item.get("out", 0) or 0)
            failed = self._is_failure(item.get("status"))
            row = self._model(provider_id, model, day)
            self._add(row, "requests", 1)
            self._add(row, "in_other", io)
            self._add(row, "in_cached", ic)
            self._add(row, "out", out)
            if bot:
                brow = self._bot_model(bot, provider_id, model, day)
                self._add(brow, "requests", 1)
                self._add(brow, "in_other", io)
                self._add(brow, "in_cached", ic)
                self._add(brow, "out", out)
                if failed:
                    self._add(brow, "failures", 1)
            if profile_id:
                prow = self._profile_model(profile_id, profile_name, provider_id, model, day)
                self._add(prow, "requests", 1)
                self._add(prow, "in_other", io)
                self._add(prow, "in_cached", ic)
                self._add(prow, "out", out)
                if bot:
                    pbrow = self._profile_bot_model(
                        profile_id, profile_name, bot, provider_id, model, day
                    )
                    self._add(pbrow, "requests", 1)
                    self._add(pbrow, "in_other", io)
                    self._add(pbrow, "in_cached", ic)
                    self._add(pbrow, "out", out)
                    if failed:
                        self._add(pbrow, "failures", 1)
                if failed:
                    self._add(prow, "failures", 1)
            if failed:
                self._add(row, "failures", 1)
            merged += 1
        try:
            current_watermark = float(self._data.get("watermark") or 0.0)
        except Exception:
            current_watermark = 0.0
        advanced = cutoff > current_watermark
        if advanced:
            self._data["watermark"] = cutoff
        self._backfill_floor = max(self._backfill_floor, cutoff)
        if merged or advanced:
            self._flush()
        return merged

    # ── 输出 ──────────────────────────────────────────────────────
    @staticmethod
    def _summarize_models(models: Dict[str, Any]) -> Dict[str, Any]:
        rows: List[Dict[str, Any]] = []
        total_tokens = 0
        total_requests = 0
        total_est = 0
        total_failures = 0
        for pid, row in (models or {}).items():
            if not isinstance(row, dict):
                continue
            measured = (
                int(row.get("in_other", 0))
                + int(row.get("in_cached", 0))
                + int(row.get("out", 0))
            )
            estimated = int(row.get("est_tokens", 0))
            requests = int(row.get("requests", 0))
            failures = int(row.get("failures", 0))
            total_tokens += measured
            total_est += estimated
            total_requests += requests
            total_failures += failures
            rows.append(
                {
                    "provider_id": pid,
                    "model": row.get("model", ""),
                    "requests": requests,
                    "in_other": int(row.get("in_other", 0)),
                    "in_cached": int(row.get("in_cached", 0)),
                    "out": int(row.get("out", 0)),
                    "measured_tokens": measured,
                    "est_tokens": estimated,
                    "failures": failures,
                }
            )
        rows.sort(key=lambda r: r["measured_tokens"], reverse=True)
        return {
            "models": rows,
            "total_tokens": total_tokens,
            "total_requests": total_requests,
            "total_est_tokens": total_est,
            "total_failures": total_failures,
        }

    def snapshot(self, *, now: Optional[float] = None) -> Dict[str, Any]:
        day = self.day_key(now)
        bucket = self._bucket(day)
        summary = self._summarize_models(bucket.get("models") or {})
        profiles: List[Dict[str, Any]] = []
        for profile_id, entry in (bucket.get("profiles") or {}).items():
            if not isinstance(entry, dict):
                continue
            psummary = self._summarize_models(entry.get("models") or {})
            profiles.append(
                {
                    "profile_id": profile_id,
                    "name": entry.get("name") or (profile_id or "未记录配置文件（旧数据）"),
                    "requests": psummary["total_requests"],
                    "measured_tokens": psummary["total_tokens"],
                    "est_tokens": psummary["total_est_tokens"],
                    "failures": psummary["total_failures"],
                    "models": psummary["models"],
                    "bots": entry.get("bots") or {},
                }
            )
        profiles.sort(key=lambda p: p["name"])
        return {
            "day": day,
            "reset_hour": self.reset_hour,
            "total_tokens": summary["total_tokens"],
            "total_requests": summary["total_requests"],
            "total_est_tokens": summary["total_est_tokens"],
            "total_failures": summary["total_failures"],
            "models": summary["models"],
            "bots": bucket.get("bots") or {},
            "profiles": profiles,
        }

    # ── 落盘与清理 ────────────────────────────────────────────────
    def _flush(self) -> None:
        if not self._day:
            return
        path = self._path(self._day)
        tmp = path.with_suffix(".json.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with tmp.open("w", encoding="utf-8") as fh:
                json.dump(self._data, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except Exception:
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass

    def close(self, *, now: Optional[float] = None) -> None:
        """插件停用/重载前记录活跃水位并落盘，下次启动只补离线期间的宿主行。"""
        if not self._day:
            return
        self._advance_watermark(now)
        self._flush()

    def prune(self, *, now: Optional[float] = None) -> int:
        now = self._clock() if now is None else now
        keep_from = self.day_key(now - self.keep_days * 86400)
        removed = 0
        try:
            for path in sorted(self.root.glob("*.json")):
                if path.stem < keep_from:
                    path.unlink()
                    removed += 1
        except Exception:
            pass
        return removed
