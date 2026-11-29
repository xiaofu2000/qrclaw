"""会话搜索与导出接口：搜索在 /v1/search/sessions，导出在 /v1/sessions/{session_id}/export。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from qrclaw.workspace import Workspace

from .session_search import export_session, search_sessions


def build_session_search_router(workspace: Workspace) -> APIRouter:
    """当前工作空间的会话搜索与导出接口。"""
    router = APIRouter()

    @router.get("/v1/search/sessions")
    def search_sessions_api(q: str = "", limit: int = Query(default=20, ge=1, le=100)) -> dict[str, Any]:
        """全文搜索主会话的标题和用户/助手正文；空关键词返回空结果。"""
        return search_sessions(workspace.sessions_dir, q, limit)

    @router.get("/v1/sessions/{session_id}/export")
    def export_session_api(session_id: str, format: str = "md") -> Response:
        """下载会话：md 是方便阅读的 Markdown，json 是完整会话数据。"""
        if format not in ("md", "json"):
            raise HTTPException(status_code=400, detail="导出格式只支持 md 或 json")
        exported = export_session(workspace.sessions_dir, session_id, format)
        if exported is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        body, media_type, disposition = exported
        return Response(content=body, media_type=media_type, headers={"Content-Disposition": disposition})

    return router
