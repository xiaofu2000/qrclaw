"""会话搜索与导出接口：搜索在 /v1/search/sessions，导出在 /v1/sessions/{session_id}/export。"""
from __future__ import annotations

from fastapi import APIRouter

from qrclaw.workspace import Workspace


def build_session_search_router(workspace: Workspace) -> APIRouter:
    """当前工作空间的会话搜索与导出接口。"""
    router = APIRouter()
    return router
