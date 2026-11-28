"""对话附件的存取。文件放在工作空间的 uploads/<会话 ID>/ 下，会话消息里只保存引用。"""
from __future__ import annotations

from qrclaw.workspace import Workspace


def delete_session_attachments(workspace: Workspace, session_id: str) -> None:
    """删除会话时清掉它的全部附件；没有附件时什么都不做。"""
