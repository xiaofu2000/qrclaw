"""定时任务接口：心跳与定时整理记忆的状态，挂在 /v1/schedule 下。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from qrclaw.workspace import Workspace

from .scheduler import get_scheduler


def build_scheduler_router(workspace: Workspace) -> APIRouter:
    """当前工作空间的定时任务接口。"""
    router = APIRouter(prefix="/v1/schedule")

    @router.get("/status")
    def schedule_status() -> dict[str, Any]:
        """心跳是否开启、间隔、上次/下次执行时间、最近结果；定时整理是否开启、时间、下次触发时间、上次触发情况。"""
        return get_scheduler(workspace).status()

    @router.post("/heartbeat/run")
    def run_heartbeat_now() -> dict[str, Any]:
        """立即在后台执行一次心跳任务，不等执行完就返回；结果稍后出现在状态的 history 里。"""
        scheduler = get_scheduler(workspace)
        result = scheduler.run_heartbeat_now()
        return {**result, "status": scheduler.status()}

    return router
