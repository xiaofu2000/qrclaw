"""对话附件接口：上传和读取文件/图片，挂在 /v1/sessions/{session_id}/files 下。"""
from __future__ import annotations

from fastapi import APIRouter

from qrclaw.workspace import Workspace


def build_upload_router(workspace: Workspace) -> APIRouter:
    """当前工作空间的附件接口。"""
    router = APIRouter()
    return router
