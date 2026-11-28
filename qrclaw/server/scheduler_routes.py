"""定时任务接口：心跳与定时整理记忆的状态，挂在 /v1/schedule 下。"""
from __future__ import annotations

from fastapi import APIRouter

from qrclaw.workspace import Workspace


def build_scheduler_router(workspace: Workspace) -> APIRouter:
    """当前工作空间的定时任务接口。"""
    router = APIRouter(prefix="/v1/schedule")
    return router
