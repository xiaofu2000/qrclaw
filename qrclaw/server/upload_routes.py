"""对话附件接口：上传和读取文件/图片，挂在 /v1/sessions/{session_id}/files 下。

上传的请求体就是文件的原始字节（Content-Type 为文件类型），不用 multipart 表单，免去额外依赖。
"""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from starlette.requests import ClientDisconnect

from qrclaw import attachments
from qrclaw.attachments import AttachmentError
from qrclaw.memory.context.session import Session
from qrclaw.memory.context.session.session import session_file_path
from qrclaw.workspace import Workspace


def build_upload_router(workspace: Workspace) -> APIRouter:
    """当前工作空间的附件接口。"""
    router = APIRouter()

    def ensure_session(session_id: str) -> None:
        """会话 ID 不安全返回 400，会话不存在返回 404。"""
        try:
            path = session_file_path(workspace.sessions_dir, session_id)
            attachments.session_upload_dir(workspace, session_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="无效的会话 ID") from None
        if not path.exists():
            raise HTTPException(status_code=404, detail="会话不存在")

    def check_file_id(file_id: str) -> None:
        try:
            attachments.check_file_id(file_id)
        except AttachmentError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @router.post("/v1/sessions/{session_id}/files")
    async def upload_file(session_id: str, request: Request, name: str = Query(default="", max_length=1024)):
        """边读边写临时文件，超过大小上限立即停止读取；返回写入消息的附件引用。"""
        ensure_session(session_id)
        declared_length = request.headers.get("content-length", "")
        if declared_length.isdigit() and int(declared_length) > attachments.MAX_FILE_BYTES:
            raise HTTPException(status_code=413, detail=f"文件超过 {attachments.MAX_FILE_BYTES // (1024 * 1024)} MB 上限")
        upload = attachments.PendingUpload(workspace, session_id)
        try:
            async for chunk in request.stream():
                if chunk:
                    upload.write(chunk)
            return upload.finish(name, request.headers.get("content-type", ""))
        except AttachmentError as exc:
            upload.abort()
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
        except ClientDisconnect:
            upload.abort()
            raise HTTPException(status_code=400, detail="上传中断，请重试") from None
        except BaseException:
            upload.abort()
            raise

    @router.get("/v1/sessions/{session_id}/files/{file_id}")
    def download_file(session_id: str, file_id: str) -> FileResponse:
        """返回附件内容；文本一律按 text/plain 返回，避免被浏览器当成网页执行。"""
        ensure_session(session_id)
        check_file_id(file_id)
        try:
            ref, path = attachments.get_attachment(workspace, session_id, file_id)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="附件不存在或已被删除") from None
        media_type = ref["mime"] if ref["kind"] == attachments.IMAGE else "text/plain; charset=utf-8"
        return FileResponse(path, media_type=media_type, headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(ref['name'])}",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, max-age=3600",
        })

    @router.delete("/v1/sessions/{session_id}/files/{file_id}")
    def delete_file(session_id: str, file_id: str) -> dict[str, bool]:
        """移除还没发送的附件；已经发送、被消息引用的附件不能单独删除。"""
        ensure_session(session_id)
        check_file_id(file_id)
        session = Session(workspace.sessions_dir, session_id)
        if file_id in attachments.referenced_ids(session.messages):
            raise HTTPException(status_code=409, detail="附件已随消息发送，不能单独删除")
        try:
            attachments.get_attachment(workspace, session_id, file_id)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="附件不存在或已被删除") from None
        attachments.delete_attachment_files(workspace, session_id, [file_id])
        return {"deleted": True}

    return router
