"""插件生命周期里的小工具。"""

from __future__ import annotations

import asyncio
from typing import Optional


async def stop_task(task: Optional["asyncio.Task"]) -> None:
    """取消插件自己的后台任务并等它收尾，不向外抛取消异常。

    ``asyncio.CancelledError`` 在 Python 3.8+ 继承 ``BaseException``，
    ``except Exception`` 抓不到 ``await task`` 抛出的取消异常；它会从
    ``terminate()`` 冒到宿主的 ``star_manager._terminate_plugin()``，把宿主
    卸载/重载/覆盖安装插件的 dashboard 请求一并取消，页面报 500
    ``Internal server error``。取消的是插件自己的巡检任务，取消结果本身
    就是正常收尾，这里显式吞掉。
    """
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:
        pass
