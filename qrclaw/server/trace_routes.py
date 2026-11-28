"""运行轨迹接口：每次调用模型的提示词、返回和用量，挂在 /v1/sessions/{session_id}/traces 下。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from qrclaw import trace
from qrclaw.workspace import Workspace

from .errors import NOT_FOUND, http_errors


def build_trace_router(workspace: Workspace) -> APIRouter:
    """当前工作空间的运行轨迹接口；主会话和子会话（sub-...）都能查。"""
    router = APIRouter()

    def ensure_session(session_id: str) -> None:
        """只校验会话文件是否存在，不整份读取会话，便于运行中频繁刷新。"""
        try:
            trace.session_traces_dir(workspace.root, session_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="会话不存在") from None
        if not (workspace.sessions_dir / f"{session_id}.json").is_file():
            raise HTTPException(status_code=404, detail="会话不存在")

    @router.get("/v1/sessions/{session_id}/traces")
    def list_traces(session_id: str) -> dict[str, Any]:
        """按调用顺序返回轻量摘要，不含提示词和返回正文。"""
        ensure_session(session_id)
        items = trace.list_traces(workspace.root, session_id)
        return {"items": items, "total": len(items)}

    @router.get("/v1/sessions/{session_id}/traces/{index}")
    def get_trace(session_id: str, index: int) -> dict[str, Any]:
        """单次调用的完整记录：messages、工具定义、模型返回和用量。"""
        ensure_session(session_id)
        with http_errors(NOT_FOUND):
            return trace.get_trace(workspace.root, session_id, index)

    return router
