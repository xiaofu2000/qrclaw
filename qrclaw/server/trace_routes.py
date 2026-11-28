"""运行轨迹接口：每次调用模型的提示词、返回和用量，挂在 /v1/sessions/{session_id}/traces 下。"""
from __future__ import annotations

from fastapi import APIRouter

from qrclaw.workspace import Workspace


def build_trace_router(workspace: Workspace) -> APIRouter:
    """当前工作空间的运行轨迹接口。"""
    router = APIRouter()
    return router
