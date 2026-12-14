"""按“对话模型”记账：唯一主维度是 provider_id。

口径：请求数、输入未缓存 / 缓存 token、输出 token、失败数按模型分桶；
另外按 bot 账号分栏（池子共用，账分得清）。跨天按 reset_hour 切；
估算 token 单独一列，不混进实测。宿主 provider_stats 表只读用于启动补账，
补的是本插件启动之前的今日数据（之后的行由实时记账负责，不重复计）。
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


class Ledger:
    """一个自然日（按 reset_hour 切）一张账，按模型与 bot 分桶。"""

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

    def begin(self, now: Optional[float] = None) -> str:
        """插件启动或日切时调用：载入当日账，返回日键。"""
        now = self._clock() if now is None else now
        if not self.started_at:
            self.started_at = now
        day = self.day_key(now)
        self._load(day)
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
        now: Optional[float] = None,
    ) -> None:
        day = self.day_key(now)
        self._add(self._model(provider_id, model, day), "requests", 1)
        if bot:
            self._add(self._bot_model(bot, provider_id, model, day), "requests", 1)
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
        now: Optional[float] = None,
    ) -> int:
        day = self.day_key(now)
        self._add(self._model(provider_id, model, day), "in_other", input_other)
        self._add(self._model(provider_id, model, day), "in_cached", input_cached)
        self._add(self._model(provider_id, model, day), "out", output)
        if bot:
            bot_row = self._bot_model(bot, provider_id, model, day)
            self._add(bot_row, "in_other", input_other)
            self._add(bot_row, "in_cached", input_cached)
            self._add(bot_row, "out", output)
        self._flush()
        return int(input_other) + int(input_cached) + int(output)

    def record_estimate(
        self,
        provider_id: str,
        *,
        chars: int,
        model: str = "",
        bot: str = "",
        now: Optional[float] = None,
    ) -> int:
        """模型不透传 usage 时的估算，单独一列，绝不混进实测总数。"""
        tokens = max(0, int(chars) // 3)
        if tokens <= 0:
            return 0
        day = self.day_key(now)
        self._add(self._model(provider_id, model, day), "est_tokens", tokens)
        if bot:
            self._add(self._bot_model(bot, provider_id, model, day), "est_tokens", tokens)
        self._flush()
        return tokens

    def record_failure(
        self,
        provider_id: str,
        *,
        model: str = "",
        bot: str = "",
        now: Optional[float] = None,
    ) -> None:
        day = self.day_key(now)
        self._add(self._model(provider_id, model, day), "failures", 1)
        if bot:
            self._add(self._bot_model(bot, provider_id, model, day), "failures", 1)
        self._flush()

    # ── 补账 ──────────────────────────────────────────────────────
    def backfill(self, rows: Iterable[Dict[str, Any]], *, now: Optional[float] = None) -> int:
        """并入宿主 provider_stats 里本插件启动之前的今日数据；只读那张表。"""
        now = self._clock() if now is None else now
        day = self.day_key(now)
        cutoff = self.started_at or now
        merged = 0
        for item in rows:
            provider_id = str(item.get("provider_id") or "")
            if not provider_id:
                continue
            created = float(item.get("created_at") or 0.0)
            if created and created >= cutoff:
                continue
            row = self._model(provider_id, str(item.get("model") or ""), day)
            self._add(row, "requests", 1)
            self._add(row, "in_other", int(item.get("in_other", 0) or 0))
            self._add(row, "in_cached", int(item.get("in_cached", 0) or 0))
            self._add(row, "out", int(item.get("out", 0) or 0))
            if str(item.get("status") or "") == "error":
                self._add(row, "failures", 1)
            merged += 1
        if merged:
            self._flush()
        return merged

    # ── 输出 ──────────────────────────────────────────────────────
    def snapshot(self, *, now: Optional[float] = None) -> Dict[str, Any]:
        day = self.day_key(now)
        bucket = self._bucket(day)
        models: List[Dict[str, Any]] = []
        total_tokens = 0
        total_requests = 0
        total_est = 0
        total_failures = 0
        for pid, row in (bucket.get("models") or {}).items():
            measured = int(row.get("in_other", 0)) + int(row.get("in_cached", 0)) + int(row.get("out", 0))
            estimated = int(row.get("est_tokens", 0))
            total_tokens += measured
            total_est += estimated
            total_requests += int(row.get("requests", 0))
            total_failures += int(row.get("failures", 0))
            models.append(
                {
                    "provider_id": pid,
                    "model": row.get("model", ""),
                    "requests": int(row.get("requests", 0)),
                    "in_other": int(row.get("in_other", 0)),
                    "in_cached": int(row.get("in_cached", 0)),
                    "out": int(row.get("out", 0)),
                    "measured_tokens": measured,
                    "est_tokens": estimated,
                    "failures": int(row.get("failures", 0)),
                }
            )
        models.sort(key=lambda r: r["measured_tokens"], reverse=True)
        return {
            "day": day,
            "reset_hour": self.reset_hour,
            "total_tokens": total_tokens,
            "total_requests": total_requests,
            "total_est_tokens": total_est,
            "total_failures": total_failures,
            "models": models,
            "bots": bucket.get("bots") or {},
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
