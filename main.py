"""astr接力 —— AstrBot 适配层。

装上即用：按每个配置文件的主对话模型 + 回退对话模型第一个自动接力，
支持 tok / 次 / 时分 / 天 四种轮换模式；每 10 分钟对账并跟随宿主配置；
配置项与面板都没有选模型的入口。
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from pathlib import Path
from typing import Any, List, Optional

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

from .relay import __version__
from .relay.ledger import Ledger
from .relay.lifecycle import stop_task
from .relay.panel import PanelApi
from .relay.policy import ProfileRotations, ProviderCatalog
from .relay.router import Router, SYNC_INTERVAL
from .relay.state import StateStore

PLUGIN_NAME = "astrbot_plugin_astr_relay"
DATA_DIR_NAME = "astr_relay"
_ON_AGENT_DONE = getattr(filter, "on_agent_done", None)


class AstrRelayPlugin(Star):
    def __init__(self, context: Context, config: Optional[dict] = None) -> None:
        super().__init__(context)
        self.context = context
        self.config = config if config is not None else {}
        self.plugin_name = PLUGIN_NAME
        self.sync_interval = SYNC_INTERVAL
        self.data_dir = self._resolve_data_dir()
        self.pool = ProviderCatalog()
        self.ledger = Ledger(self.data_dir, reset_hour=self._reset_hour())
        self.state = StateStore(self.data_dir)
        self.rotations = ProfileRotations(on_change=self._save_rotations)
        self.rotations.load(self.state.data.get("rotations"))
        self.router = Router(self)
        self.panel = PanelApi(self)
        self._task: Optional[asyncio.Task] = None
        self._registered: List[str] = []

    # ── 配置（都没有选模型的项）──────────────────────────────────
    @property
    def enabled(self) -> bool:
        try:
            return bool(self.config.get("enable", True))
        except Exception:
            return True

    @property
    def quota_guard(self) -> bool:
        try:
            return bool(self.config.get("quota_guard", True))
        except Exception:
            return True

    def _save_rotations(self) -> None:
        try:
            self.state.data["rotations"] = self.rotations.dump()
            self.state.save()
        except Exception:
            pass

    def _reset_hour(self) -> int:
        try:
            return int(self.config.get("day_reset_hour", 0)) % 24
        except Exception:
            return 0

    @staticmethod
    def _resolve_data_dir() -> Path:
        try:
            from astrbot.core.utils.astrbot_path import get_astrbot_data_path

            base = Path(get_astrbot_data_path())
        except Exception:
            base = Path("data")
        path = base / "plugin_data" / DATA_DIR_NAME
        try:
            path.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        return path

    # ── 生命周期 ──────────────────────────────────────────────────
    async def initialize(self) -> None:
        self.ledger.begin()
        self.router.sync(force=True)
        await self._backfill()
        self.router.sync(force=True)
        self._registered = self.panel.register(self.context)
        self._task = asyncio.create_task(self._loop())

    async def terminate(self) -> None:
        task, self._task = self._task, None
        await stop_task(task)
        ledger = getattr(self, "ledger", None)
        if ledger is not None:
            try:
                ledger.close()
            except Exception:
                pass

    def _profile_of_umo(self, umo: str):
        if not umo:
            return "", ""
        mgr = getattr(self.context, "astrbot_config_mgr", None)
        if mgr is not None:
            try:
                info = mgr.get_conf_info(umo)
                if isinstance(info, dict):
                    pid = str(info.get("id") or "default") or "default"
                    name = "默认配置文件" if pid == "default" else str(info.get("name") or pid)
                    return pid, name
            except Exception:
                pass
        return "", ""

    async def _load_host_usage_rows(self, get_db, boundary: float):
        try:
            from sqlmodel import select
        except Exception:
            return []
        try:
            from astrbot.core.db.po import ChatRequestStat
        except Exception:
            ChatRequestStat = None
        try:
            from astrbot.core.db.po import ProviderStat
        except Exception:
            ProviderStat = None

        async def _query(model):
            try:
                async with get_db().get_db() as session:
                    result = await session.execute(
                        select(model).where(
                            model.created_at >= datetime.fromtimestamp(boundary)
                        )
                    )
                    return list(result.scalars().all())
            except Exception:
                return None

        if ChatRequestStat is not None:
            rows = await _query(ChatRequestStat)
            if rows is not None:
                return rows
        if ProviderStat is not None:
            rows = await _query(ProviderStat)
            return rows or []
        return []

    async def _backfill(self) -> None:
        """只读宿主请求账表（4.30+ chat_request_stats，旧版 provider_stats），
        按持久化活跃水位并入离线期间的今日数据；重复启动不重复计数。"""
        get_db = getattr(self.context, "get_db", None)
        if not callable(get_db):
            return
        started = self.ledger.started_at or time.time()
        boundary = self.ledger.day_start(started)
        rows = await self._load_host_usage_rows(get_db, boundary)
        items = []
        for row in rows:
            try:
                created = row.created_at.timestamp() if row.created_at else 0.0
            except Exception:
                created = 0.0
            umo = str(getattr(row, "umo", "") or "")
            profile_id, profile_name = self._profile_of_umo(umo)
            bot = umo.split(":", 1)[0] if umo else ""
            items.append(
                {
                    "provider_id": getattr(row, "provider_id", "") or "",
                    "model": getattr(row, "provider_model", "") or "",
                    "in_other": getattr(row, "token_input_other", 0) or 0,
                    "in_cached": getattr(row, "token_input_cached", 0) or 0,
                    "out": getattr(row, "token_output", 0) or 0,
                    "status": getattr(row, "status", "") or "",
                    "created_at": created,
                    "umo": umo,
                    "bot": bot,
                    "profile_id": profile_id,
                    "profile_name": profile_name,
                }
            )
        try:
            merged = self.ledger.backfill(items)
            if merged:
                logger.info(f"[astr接力] 补账 {merged} 条今日记录")
        except Exception:
            pass

    async def _loop(self) -> None:
        last_check = time.time()
        while True:
            try:
                await asyncio.sleep(5)
                now = time.time()
                if self.ledger._day and self.ledger.day_key(now) != self.ledger._day:
                    self.ledger.begin(now)
                    self.ledger.prune(now=now)
                    self.router.note("day", "日切：" + self.ledger.day_key(now))
                if now - last_check >= self.sync_interval:
                    self.router.sync(force=True, now=now)
                    last_check = now
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(f"[astr接力] 巡检出错: {exc}")

    # ── 事件接线 ──────────────────────────────────────────────────
    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_message(self, event: AstrMessageEvent) -> None:
        try:
            await self.router.on_event(event)
        except Exception as exc:
            logger.warning(f"[astr接力] 选模型出错: {exc}")

    @filter.on_llm_request()
    async def on_llm_request(self, event: AstrMessageEvent, req: Any = None) -> None:
        try:
            await self.router.on_llm_request(event, req)
        except Exception as exc:
            logger.warning(f"[astr接力] 计数出错: {exc}")

    @filter.on_llm_response()
    async def on_llm_response(self, event: AstrMessageEvent, response: Any = None) -> None:
        try:
            await self.router.on_llm_response(event, response)
        except Exception as exc:
            logger.warning(f"[astr接力] 归因出错: {exc}")

    if _ON_AGENT_DONE is not None:
        @_ON_AGENT_DONE()
        async def on_agent_done(
            self, event: AstrMessageEvent, run_context: Any = None, response: Any = None
        ) -> None:
            try:
                await self.router.on_agent_done(event, run_context, response)
            except Exception as exc:
                logger.warning(f"[astr接力] 失败归因出错: {exc}")
