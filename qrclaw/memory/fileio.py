"""记忆层共用的文件读写：原子替换写入与文件状态签名。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4


def atomic_write(path: Path, content: str, *, before_replace: Callable[[str], None] | None = None) -> None:
    """先写同目录临时文件再整体替换，写到一半失败时原文件不变。

    before_replace 在临时文件写好、替换之前调用，抛异常则放弃本次写入。
    """
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temp.write_text(content, encoding="utf-8")
        if before_replace is not None:
            before_replace(content)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def atomic_write_json(path: Path, data: Any) -> None:
    """按统一格式（保留中文、缩进 2）原子写入 JSON。"""
    atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2))


def file_signature(path: Path) -> tuple[int, int, int, int] | None:
    """文件身份与状态，文件不存在时返回 None；用来判断内存缓存是否还与磁盘一致。

    写入都经原子替换，每次换成新文件（新 inode、新 ctime），
    时间戳精度粗的文件系统上也能分辨出别人刚写过的同样大小的内容。
    """
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size
