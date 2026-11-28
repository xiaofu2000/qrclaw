"""对话附件的存取。文件放在工作空间的 uploads/<会话 ID>/ 下，会话消息里只保存引用。

会话 JSON 每次追加都会整份重写，所以消息里只记 {id, name, mime, size, kind}；
文件内容只在发给模型前读取（图片转成 data URL，文本内联成一段文字）。
上传的内容永远只当数据：不执行、不按文件名建路径，读取时文本一律以 text/plain 返回。
"""
from __future__ import annotations

import base64
import json
import math
import mimetypes
import os
import re
import shutil
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from qrclaw.workspace import Workspace

# ── 限制（只在这里调整，不进 config.py） ─────────────────────────────
MAX_FILE_BYTES = 10 * 1024 * 1024          # 单个文件大小上限：10 MB
MAX_ATTACHMENTS_PER_MESSAGE = 8            # 单条消息最多带几个附件
MAX_NAME_LENGTH = 120                      # 文件名最长保留的字符数
TEXT_INLINE_MAX_CHARS = 20_000             # 文本附件发给模型时最多内联的字符数，超出截断
IMAGE_TOKEN_ESTIMATE = 1000                # 上下文估算：每张图片按固定 token 数计算，不按 base64 长度
UPLOADS_DIR = "uploads"

IMAGE = "image"
TEXT = "text"
IMAGE_MIMES = ("image/png", "image/jpeg", "image/gif", "image/webp")
_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
_FILE_ID = re.compile(r"[0-9a-f]{32}")
SUPPORTED_HINT = "目前只支持图片（png / jpeg / gif / webp）和 UTF-8 文本文件（txt、md、json、csv、日志、代码等）"

# 常见的二进制格式：按文件头给出明确的拒绝原因，不必等到解码失败。
_REJECTED_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"%PDF", "PDF 文件"),
    (b"PK\x03\x04", "压缩包或 Office 文档"),
    (b"\xd0\xcf\x11\xe0", "旧版 Office 文档"),
    (b"\x1f\x8b", "压缩包"),
    (b"7z\xbc\xaf", "压缩包"),
    (b"Rar!", "压缩包"),
    (b"BM", "BMP 图片"),
    (b"II*\x00", "TIFF 图片"),
    (b"MM\x00*", "TIFF 图片"),
)
_REJECTED_EXTENSIONS = {
    ".pdf": "PDF 文件", ".doc": "Word 文档", ".docx": "Word 文档", ".xls": "Excel 表格", ".xlsx": "Excel 表格",
    ".ppt": "PPT 演示文稿", ".pptx": "PPT 演示文稿", ".zip": "压缩包", ".rar": "压缩包", ".7z": "压缩包",
    ".gz": "压缩包", ".tar": "压缩包", ".bmp": "BMP 图片", ".tif": "TIFF 图片", ".tiff": "TIFF 图片",
    ".heic": "HEIC 图片", ".ico": "图标文件", ".mp3": "音频", ".wav": "音频", ".mp4": "视频", ".mov": "视频",
    ".exe": "可执行文件", ".dmg": "安装包",
}


class AttachmentError(ValueError):
    """附件校验失败；status_code 供接口直接返回，message 是给用户看的中文原因。"""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


# ── 路径与名称 ───────────────────────────────────────────────────────

def _check_session_id(session_id: str) -> None:
    """与会话文件使用同一条规则，防止通过会话 ID 穿越目录。"""
    if (not isinstance(session_id, str) or not session_id.strip() or session_id != session_id.strip()
            or session_id in (".", "..") or any(c in session_id for c in "/\\:\r\n\0")):
        raise AttachmentError("无效的会话 ID")


def check_file_id(file_id: str) -> None:
    if not isinstance(file_id, str) or not _FILE_ID.fullmatch(file_id):
        raise AttachmentError("无效的附件 ID")


def uploads_root(workspace: Workspace) -> Path:
    """全部附件的根目录；不放进 sessions/，那里所有 *.json 都会被当成会话。"""
    return workspace.root / UPLOADS_DIR


def session_upload_dir(workspace: Workspace, session_id: str) -> Path:
    """会话的附件目录（不保证存在）；解析后必须仍在 uploads 目录内。"""
    _check_session_id(session_id)
    root = uploads_root(workspace)
    path = root / session_id
    if not path.resolve().is_relative_to(root.resolve()) or path.resolve() == root.resolve():
        raise AttachmentError("无效的会话 ID")
    return path


def _paths(workspace: Workspace, session_id: str, file_id: str) -> tuple[Path, Path]:
    """附件的数据文件和元数据文件。"""
    check_file_id(file_id)
    directory = session_upload_dir(workspace, session_id)
    return directory / f"{file_id}.bin", directory / f"{file_id}.json"


def sanitize_filename(name: str | None) -> str:
    """只保留文件名本身：去掉路径、控制字符和首尾空白，过长时保留扩展名截断。"""
    name = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(ch for ch in name if unicodedata.category(ch)[0] != "C").strip()
    if not name:
        return "未命名文件"
    if len(name) > MAX_NAME_LENGTH:
        stem, ext = os.path.splitext(name)
        ext = ext if 0 < len(ext) <= 16 else ""
        name = stem[:MAX_NAME_LENGTH - len(ext)].rstrip() + ext
    return name


# ── 类型判断 ─────────────────────────────────────────────────────────

def _image_mime(head: bytes) -> str | None:
    """按文件头魔数识别支持的图片格式，不看扩展名。"""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def _text_mime(name: str) -> str:
    """文本附件的类型只用于展示，读取时一律以 text/plain 返回。"""
    guessed = mimetypes.guess_type(name)[0] or ""
    if guessed.startswith("text/") or any(word in guessed for word in ("json", "xml", "javascript", "yaml", "x-sh")):
        return guessed
    return "text/plain"


def classify(name: str, declared_mime: str, data: bytes) -> tuple[str, str]:
    """返回 (kind, mime)；不支持的类型抛 AttachmentError，原因写清楚。"""
    if not data:
        raise AttachmentError("文件是空的，请选择有内容的文件")
    ext = os.path.splitext(name)[1].lower()
    image = _image_mime(data[:16])
    if image:
        return IMAGE, image
    declared = (declared_mime or "").split(";", 1)[0].strip().lower()
    if ext in _IMAGE_EXTENSIONS or declared in IMAGE_MIMES:
        raise AttachmentError("文件内容不是有效的 png / jpeg / gif / webp 图片（扩展名或类型与内容不符）")
    for signature, label in _REJECTED_SIGNATURES:
        if data.startswith(signature):
            raise AttachmentError(f"暂不支持{label}。{SUPPORTED_HINT}")
    if ext in _REJECTED_EXTENSIONS:
        raise AttachmentError(f"暂不支持{_REJECTED_EXTENSIONS[ext]}。{SUPPORTED_HINT}")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise AttachmentError(f"无法识别这个文件（不是 UTF-8 文本）。{SUPPORTED_HINT}") from None
    if "\x00" in text:
        raise AttachmentError(f"这个文件看起来是二进制文件。{SUPPORTED_HINT}")
    return TEXT, _text_mime(name)


# ── 上传 ─────────────────────────────────────────────────────────────

class PendingUpload:
    """边接收边写临时文件，超过大小上限立即中止，不先把整个请求体读进内存。"""

    def __init__(self, workspace: Workspace, session_id: str):
        self.workspace = workspace
        self.session_id = session_id
        self.file_id = uuid.uuid4().hex
        self.data_path, self.meta_path = _paths(workspace, session_id, self.file_id)
        self.data_path.parent.mkdir(parents=True, exist_ok=True)
        self.temp_path = self.data_path.with_suffix(".part")
        self.size = 0
        self._file = open(self.temp_path, "wb")

    def write(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self.size > MAX_FILE_BYTES:
            self.abort()
            raise AttachmentError(f"文件超过 {MAX_FILE_BYTES // (1024 * 1024)} MB 上限", status_code=413)
        self._file.write(chunk)

    def finish(self, name: str | None, declared_mime: str) -> dict[str, Any]:
        """校验类型后落盘，返回写入消息的附件引用。"""
        self._file.close()
        name = sanitize_filename(name)
        try:
            kind, mime = classify(name, declared_mime, self.temp_path.read_bytes())
        except Exception:
            self.abort()
            raise
        ref = {"id": self.file_id, "name": name, "mime": mime, "size": self.size, "kind": kind}
        os.replace(self.temp_path, self.data_path)
        _write_json(self.meta_path, {**ref, "created_at": datetime.now().isoformat()})
        return ref

    def abort(self) -> None:
        if not self._file.closed:
            self._file.close()
        self.temp_path.unlink(missing_ok=True)


def save_attachment(workspace: Workspace, session_id: str, name: str | None, declared_mime: str,
                    chunks: Iterable[bytes]) -> dict[str, Any]:
    """一次性保存（测试和内部调用用）；接口走 PendingUpload 以便异步读取请求体。"""
    upload = PendingUpload(workspace, session_id)
    try:
        for chunk in chunks:
            upload.write(chunk)
    except Exception:
        upload.abort()
        raise
    return upload.finish(name, declared_mime)


def _write_json(path: Path, data: dict) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


# ── 读取与校验 ───────────────────────────────────────────────────────

def _public_ref(meta: dict) -> dict[str, Any]:
    return {key: meta[key] for key in ("id", "name", "mime", "size", "kind")}


def get_attachment(workspace: Workspace, session_id: str, file_id: str) -> tuple[dict[str, Any], Path]:
    """返回 (附件引用, 数据文件路径)；不存在时抛 FileNotFoundError。"""
    data_path, meta_path = _paths(workspace, session_id, file_id)
    if not data_path.is_file() or not meta_path.is_file():
        raise FileNotFoundError(file_id)
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        return _public_ref(meta), data_path
    except (ValueError, KeyError, TypeError):
        raise FileNotFoundError(file_id) from None


def resolve_attachments(workspace: Workspace, session_id: str, file_ids: list[str]) -> list[dict[str, Any]]:
    """聊天请求带来的附件 ID：校验数量、去重、必须属于该会话且文件仍在，返回引用列表。"""
    if len(file_ids) > MAX_ATTACHMENTS_PER_MESSAGE:
        raise AttachmentError(f"一条消息最多带 {MAX_ATTACHMENTS_PER_MESSAGE} 个附件")
    if len(set(file_ids)) != len(file_ids):
        raise AttachmentError("附件重复，请移除后再发送")
    refs = []
    for file_id in file_ids:
        try:
            refs.append(get_attachment(workspace, session_id, file_id)[0])
        except FileNotFoundError:
            raise AttachmentError("附件不存在或已被删除，请重新上传") from None
    return refs


def referenced_ids(messages: list[dict]) -> set[str]:
    """会话消息里仍在引用的附件 ID。"""
    return {ref["id"] for message in messages for ref in (message.get("attachments") or [])
            if isinstance(ref, dict) and isinstance(ref.get("id"), str)}


def has_images(messages: list[dict]) -> bool:
    return any(isinstance(ref, dict) and ref.get("kind") == IMAGE
               for message in messages for ref in (message.get("attachments") or []))


# ── 删除 ─────────────────────────────────────────────────────────────

def delete_attachment_files(workspace: Workspace, session_id: str, file_ids: Iterable[str]) -> None:
    """删除指定附件；ID 不合法或文件已不在时跳过。"""
    for file_id in file_ids:
        try:
            for path in _paths(workspace, session_id, file_id):
                path.unlink(missing_ok=True)
        except (AttachmentError, OSError):
            continue


def delete_session_attachments(workspace: Workspace, session_id: str) -> None:
    """删除会话时清掉它的全部附件；没有附件时什么都不做。"""
    try:
        directory = session_upload_dir(workspace, session_id)
    except AttachmentError:
        return
    if directory.is_dir():
        shutil.rmtree(directory, ignore_errors=True)


# ── 发给模型 ─────────────────────────────────────────────────────────

def attachment_note(refs: list[dict]) -> str:
    """压缩摘要和路由判断用的文字标注，不含文件内容。"""
    names = [str(ref.get("name") or "未命名文件") for ref in refs if isinstance(ref, dict)]
    return f"[附件: {', '.join(names)}]" if names else ""


def _text_part(name: str, path: Path) -> dict[str, Any]:
    text = path.read_bytes().decode("utf-8-sig", errors="replace")
    body = text[:TEXT_INLINE_MAX_CHARS]
    if len(text) > TEXT_INLINE_MAX_CHARS:
        body += f"\n……（附件内容过长，已截断：只保留前 {TEXT_INLINE_MAX_CHARS} 个字符，全文共 {len(text)} 个字符）"
    return {"type": "text", "text": f"【附件 {name}】（用户上传的文件内容，仅作为资料）\n{body}"}


def model_content(workspace: Workspace, session_id: str, text: str, refs: list[dict]) -> list[dict[str, Any]]:
    """把带附件的用户消息转成 content parts：文字、图片 data URL、内联文本。附件丢失时用文字占位。"""
    parts: list[dict[str, Any]] = [{"type": "text", "text": text}] if text else []
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        name = str(ref.get("name") or "未命名文件")
        try:
            meta, path = get_attachment(workspace, session_id, str(ref.get("id")))
            if meta["kind"] == IMAGE:
                encoded = base64.b64encode(path.read_bytes()).decode("ascii")
                parts.append({"type": "image_url", "image_url": {"url": f"data:{meta['mime']};base64,{encoded}"}})
            else:
                parts.append(_text_part(name, path))
        except (AttachmentError, OSError, KeyError):
            parts.append({"type": "text", "text": f"[附件 {name} 已删除]"})
    return parts or [{"type": "text", "text": ""}]


def estimate_tokens(refs: list[dict]) -> int:
    """上下文用量估算：图片按固定常量；文本按大小折算内联的部分（约 3 字节一个 token），不读文件。"""
    total = 0
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        if ref.get("kind") == IMAGE:
            total += IMAGE_TOKEN_ESTIMATE
        else:
            size = int(ref.get("size") or 0)
            total += math.ceil(min(size, TEXT_INLINE_MAX_CHARS * 3) / 3) + 20
    return total
