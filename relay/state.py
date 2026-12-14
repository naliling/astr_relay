"""池基线与变更流水：记“模型和消耗增加了还是减少了”。

职责分离：

* _conf_schema.json    宿主侧插件配置（只有三个开关）
* plugin_data/astr_relay/state.json     上次巡检的池快照、模型清单、顺序、计数基线与增减
* plugin_data/astr_relay/ledger/*.json  当日按模型 / bot 的实时计数与消耗
* plugin_data/astr_relay/changes.jsonl  每次 +模型 / -模型 / 顺序变化 一条，带前后快照

本模块不 import astrbot，单测直接喂数据。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

STATE_FILE = "state.json"
CHANGES_FILE = "changes.jsonl"
CHANGES_KEEP = 2000


def _usage_brief(entry: Optional[Dict[str, Any]]) -> Dict[str, int]:
    entry = entry or {}
    measured = int(entry.get("measured_tokens", 0) or 0)
    if not measured:
        measured = (
            int(entry.get("in_other", 0) or 0)
            + int(entry.get("in_cached", 0) or 0)
            + int(entry.get("out", 0) or 0)
        )
    return {
        "requests": int(entry.get("requests", 0) or 0),
        "measured_tokens": measured,
        "est_tokens": int(entry.get("est_tokens", 0) or 0),
    }


class StateStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.state_path = self.root / STATE_FILE
        self.changes_path = self.root / CHANGES_FILE
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        self.data: Dict[str, Any] = self._load()

    def _load(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {}
        try:
            with self.state_path.open("r", encoding="utf-8") as fh:
                loaded = json.load(fh)
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
        data.setdefault("order", [])
        data.setdefault("models", {})
        data.setdefault("counters", {})
        data.setdefault("usage_baseline", {})
        data.setdefault("last_delta", {})
        data.setdefault("usage_baseline_at", 0.0)
        data.setdefault("updated_at", 0.0)
        data.setdefault("rotations", {})
        data.setdefault("profiles", {})
        return data

    def save(self) -> None:
        tmp = self.state_path.with_suffix(".json.tmp")
        try:
            with tmp.open("w", encoding="utf-8") as fh:
                json.dump(self.data, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.state_path)
        except Exception:
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass

    def append_change(self, entry: Dict[str, Any]) -> None:
        try:
            with self.changes_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self._trim_changes()
        except Exception:
            pass

    def _trim_changes(self) -> None:
        try:
            with self.changes_path.open("r", encoding="utf-8") as fh:
                lines = fh.readlines()
            if len(lines) <= CHANGES_KEEP:
                return
            with self.changes_path.open("w", encoding="utf-8") as fh:
                fh.writelines(lines[-CHANGES_KEEP:])
        except Exception:
            pass

    def tail_changes(self, limit: int = 60) -> List[Dict[str, Any]]:
        try:
            with self.changes_path.open("r", encoding="utf-8") as fh:
                lines = fh.readlines()[-max(1, limit):]
            out: List[Dict[str, Any]] = []
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except Exception:
                    continue
                if isinstance(item, dict):
                    out.append(item)
            return out
        except Exception:
            return []

    # ── 巡检 diff ─────────────────────────────────────────────────
    def apply_sync(
        self,
        pool_sync: Dict[str, Any],
        pool_rows: List[Dict[str, Any]],
        ledger_snap: Dict[str, Any],
        *,
        now: Optional[float] = None,
    ) -> Dict[str, Any]:
        """把这次巡检相对上次快照的模型与消耗变化记下来。

        - added / removed 是模型个数与身份的变化；
        - last_delta 是每个模型相对上次巡检的消耗增量（requests / measured_tokens / est_tokens）；
        - removed 模型当日已产生的消耗冻结进 changes.jsonl，不随槽位一起消失。
        """
        now = time.time() if now is None else now
        added = list(pool_sync.get("added") or [])
        removed = list(pool_sync.get("removed") or [])
        order = list(pool_sync.get("order") or [])

        previous_models = dict(self.data.get("models") or {})
        current_models = {
            row["provider_id"]: {
                "model": row.get("model", ""),
                "adapter": row.get("adapter", ""),
                "supports_image": bool(row.get("supports_image")),
                "context_limit": int(row.get("context_limit", 0) or 0),
            }
            for row in pool_rows
        }
        ledger_rows = {m["provider_id"]: m for m in (ledger_snap.get("models") or [])}

        day = str(ledger_snap.get("day") or "")
        counters = dict(self.data.get("counters") or {})
        if counters.get("day") != day:
            counters = {"day": day, "added": 0, "removed": 0}
        counters["added"] = int(counters.get("added", 0)) + len(added)
        counters["removed"] = int(counters.get("removed", 0)) + len(removed)
        counters["models_total"] = len(current_models)

        current_usage = {pid: _usage_brief(row) for pid, row in ledger_rows.items()}
        baseline = self.data.get("usage_baseline") or {}
        deltas: Dict[str, Dict[str, int]] = {}
        for pid, cur in current_usage.items():
            base = baseline.get(pid) or {}
            deltas[pid] = {
                key: int(cur[key]) - int(base.get(key, 0) or 0) for key in cur
            }

        for pid in added:
            meta = current_models.get(pid) or {}
            self.append_change(
                {
                    "ts": now,
                    "day": day,
                    "kind": "add",
                    "provider_id": pid,
                    "model": meta.get("model", ""),
                    "adapter": meta.get("adapter", ""),
                    "text": "+ " + (meta.get("model") or pid),
                    "usage": current_usage.get(pid, _usage_brief(None)),
                }
            )
        for pid in removed:
            meta = previous_models.get(pid) or {}
            self.append_change(
                {
                    "ts": now,
                    "day": day,
                    "kind": "remove",
                    "provider_id": pid,
                    "model": meta.get("model", ""),
                    "adapter": meta.get("adapter", ""),
                    "text": "- " + (meta.get("model") or pid),
                    "usage": current_usage.get(pid, _usage_brief(None)),
                }
            )
        if pool_sync.get("order_changed"):
            self.append_change(
                {
                    "ts": now,
                    "day": day,
                    "kind": "reorder",
                    "order": order,
                    "text": "顺序变更",
                    "usage": {},
                }
            )

        self.data["order"] = order
        self.data["models"] = current_models
        self.data["counters"] = counters
        self.data["last_delta"] = deltas
        self.data["usage_baseline"] = current_usage
        self.data["usage_baseline_at"] = now
        self.data["updated_at"] = now
        self.save()
        return {
            "added": added,
            "removed": removed,
            "order_changed": bool(pool_sync.get("order_changed")),
            "deltas": deltas,
            "counters": counters,
        }
