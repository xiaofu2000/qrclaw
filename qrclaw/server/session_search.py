"""历史会话的全文搜索与导出（Markdown / JSON）。

会话文件是 ``<工作空间>/sessions/<id>.json``；``sub-*.json`` 是子 Agent 的会话，不算主会话，不搜也不导出。
只看用户和助手的正文：工具结果不搜；导出 Markdown 时工具调用只用一行说明，不放工具结果原文。
"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote

SUMMARY_PREFIX = "[SUMMARY]"
# 每个会话最多带几条命中片段，片段在命中处前后各取多少字。
MAX_MATCHES_PER_SESSION = 3
SNIPPET_RADIUS = 40
_INVALID_ID_CHARS = set("/\\:\r\n\0")


# ── 读会话 ────────────────────────────────────────────────────────────────────

def message_text(message: dict) -> str:
    """消息正文：字符串直接用；列表（OpenAI 的 content parts）取其中的 text。"""
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content
                         if isinstance(part, dict) and isinstance(part.get("text"), str))
    return ""


def is_main_session_file(path: Path) -> bool:
    return path.suffix == ".json" and not path.stem.startswith("sub-")


def session_file(sessions_dir: Path, session_id: str) -> Path | None:
    """主会话文件路径；ID 不合法、是子 Agent 会话或文件不存在时返回 None。"""
    if (not isinstance(session_id, str) or not session_id.strip() or session_id != session_id.strip()
            or any(c in _INVALID_ID_CHARS for c in session_id) or session_id.startswith("sub-")):
        return None
    path = sessions_dir / f"{session_id}.json"
    try:
        if not path.resolve().is_relative_to(sessions_dir.resolve()) or not path.is_file():
            return None
    except OSError:
        return None
    return path


def load_session(path: Path) -> dict | None:
    """读出会话数据；旧格式（整个文件就是消息列表）也统一成 {messages: [...]}。读不出时返回 None。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, list):
        data = {"messages": data}
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get("messages"), list):
        data["messages"] = []
    return data


def session_title(data: dict) -> str:
    """和会话列表一致：有标题用标题，否则取第一条用户消息的前 48 个字。"""
    if data.get("title"):
        return str(data["title"])
    first_user = next((message_text(m) for m in data["messages"] if isinstance(m, dict) and m.get("role") == "user"), "")
    return " ".join(first_user.split())[:48] or "新对话"


def _updated_at(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")


def is_summary(message: dict) -> bool:
    return message.get("role") == "assistant" and message_text(message).startswith(SUMMARY_PREFIX)


# ── 搜索 ──────────────────────────────────────────────────────────────────────

def split_terms(query: str) -> list[str]:
    """按空白切成多个词，去重，统一小写。"""
    return list(dict.fromkeys(term.lower() for term in (query or "").split()))


def make_snippet(text: str, terms: list[str], radius: int = SNIPPET_RADIUS) -> str:
    """命中处前后各取 radius 个字，压成一行；不是从头或到尾时加省略号。"""
    lowered = text.lower()
    positions = [(lowered.find(term), term) for term in terms if term in lowered]
    if not positions:
        return " ".join(text.split())[:radius * 2]
    position, term = min(positions)
    start, end = max(0, position - radius), min(len(text), position + len(term) + radius)
    body = " ".join(text[start:end].split())
    return f"{'…' if start > 0 else ''}{body}{'…' if end < len(text) else ''}"


def search_sessions(sessions_dir: Path, query: str, limit: int = 20,
                    max_matches: int = MAX_MATCHES_PER_SESSION) -> dict[str, Any]:
    """在主会话的标题和用户/助手正文里不区分大小写地搜索；多个词都要在同一个会话里出现。

    Returns:
        {items: [{id, title, updated_at, match_count, matches: [{message_index, role, snippet}]}], total}，
        按更新时间倒序；match_count 是命中的消息条数，matches 最多 max_matches 条。
    """
    terms = split_terms(query)
    if not terms or not sessions_dir.exists():
        return {"items": [], "total": 0}
    found: list[tuple[float, dict]] = []
    for path in sessions_dir.glob("*.json"):
        if not is_main_session_file(path):
            continue
        data = load_session(path)
        if data is None:
            continue
        title = session_title(data)
        hits: list[tuple[int, str, str]] = []
        seen_terms = {term for term in terms if term in title.lower()}
        for index, message in enumerate(data["messages"]):
            if not isinstance(message, dict) or message.get("role") not in ("user", "assistant"):
                continue  # 工具结果、系统消息不搜
            text = message_text(message)
            lowered = text.lower()
            present = {term for term in terms if term in lowered}
            if present:
                seen_terms |= present
                hits.append((index, message["role"], text))
        if len(seen_terms) < len(terms):
            continue
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        found.append((mtime, {
            "id": path.stem,
            "title": title,
            "updated_at": _updated_at(path),
            "match_count": len(hits),
            "matches": [{"message_index": index, "role": role, "snippet": make_snippet(text, terms)}
                        for index, role, text in hits[:max_matches]],
        }))
    found.sort(key=lambda item: item[0], reverse=True)
    return {"items": [item for _, item in found[:limit]], "total": len(found)}


# ── 导出 ──────────────────────────────────────────────────────────────────────

def _attachment_names(message: dict) -> list[str]:
    attachments = message.get("attachments")
    if not isinstance(attachments, list):
        return []
    return [str(item.get("name") or item.get("id") or "未命名附件") for item in attachments if isinstance(item, dict)]


def _tool_names(message: dict) -> list[str]:
    names = []
    for call in message.get("tool_calls") or []:
        if isinstance(call, dict):
            function = call.get("function") if isinstance(call.get("function"), dict) else {}
            names.append(str(function.get("name") or call.get("name") or "未知工具"))
    return names


def session_markdown(session_id: str, data: dict, updated_at: str) -> str:
    """导出成 Markdown：标题、时间，按顺序的用户/助手正文；工具调用一行带过，工具结果不放。"""
    title = session_title(data)
    lines = [f"# {title}", "",
             f"- 会话 ID：{session_id}",
             f"- 最后更新：{updated_at}",
             f"- 导出时间：{datetime.now():%Y-%m-%d %H:%M}", "", "---", ""]
    for message in data["messages"]:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role not in ("user", "assistant"):
            continue  # 工具结果、系统消息不导出
        text = message_text(message).strip()
        if is_summary(message):
            body = text[len(SUMMARY_PREFIX):].strip()
            lines += ["## 此前对话的压缩摘要", "",
                      "> 以下是较早的对话被压缩后留下的摘要，原文已不在会话里。", "", body, ""]
            continue
        tools = _tool_names(message) if role == "assistant" else []
        attachments = _attachment_names(message) if role == "user" else []
        if not text and not tools and not attachments:
            continue
        heading = "用户" if role == "user" else "助手（执行报告）" if message.get("kind") == "execution_report" else "助手"
        lines += [f"## {heading}", ""]
        if text:
            lines += [text, ""]
        if attachments:
            lines += [f"**附件**：{'、'.join(attachments)}", ""]
        if tools:
            lines += [f"> 调用工具：{'、'.join(tools)}", ""]
    return "\n".join(lines).rstrip() + "\n"


def content_disposition(filename: str, fallback: str) -> str:
    """下载文件名：filename 给只认 ASCII 的客户端，filename* 按 RFC 5987 带上中文名。"""
    ascii_name = re.sub(r"[^A-Za-z0-9._-]+", "_", fallback).strip("_") or "session"
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


def _safe_filename(title: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t\0]+', " ", title).strip()
    return " ".join(cleaned.split())[:60] or "会话"


def export_session(sessions_dir: Path, session_id: str, fmt: str) -> tuple[bytes, str, str] | None:
    """导出一个主会话；返回 (文件内容, 媒体类型, Content-Disposition)，会话不存在时返回 None。"""
    path = session_file(sessions_dir, session_id)
    data = load_session(path) if path is not None else None
    if data is None:
        return None
    base = f"{_safe_filename(session_title(data))}-{session_id}"
    if fmt == "json":
        raw = json.loads(path.read_text(encoding="utf-8"))  # 完整会话数据，原样导出
        body = json.dumps(raw, ensure_ascii=False, indent=2).encode("utf-8")
        return body, "application/json; charset=utf-8", content_disposition(f"{base}.json", f"session-{session_id}.json")
    body = session_markdown(session_id, data, _updated_at(path)).encode("utf-8")
    return body, "text/markdown; charset=utf-8", content_disposition(f"{base}.md", f"session-{session_id}.md")
