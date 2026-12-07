"""
trace.py —— 运行轨迹：记录每一次调用模型时发了什么、模型回了什么、花了多少 token

供学习 Agent 原理使用：在 Web 界面里按顺序查看 ReAct 循环每一步的完整提示词与返回。

- 只在当前线程绑定了会话、且处于一次任务运行中时记录；标题、记忆提取、做梦等后台调用不记录。
- 存储在 <工作空间>/traces/<会话 ID>/：index.json 是轻量摘要列表，每次调用的完整内容单独一个文件。
  不放进 sessions/，也不写进会话 JSON，避免拖慢每一步写盘和会话详情接口。
- 图片等 data: URL 落盘前换成占位文字；不记录 API Key 和请求头。
- 记录失败只写日志，绝不影响聊天本身。
"""
from __future__ import annotations

import json
import shutil
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar
from uuid import uuid4

from filelock import FileLock

from qrclaw.logger import get_logger

logger = get_logger("qrclaw.trace")
T = TypeVar("T")

TRACE_DIR_NAME = "traces"
INDEX_FILE = "index.json"
# 每个会话最多保留最近多少次调用，以及全部完整记录的总大小上限；超出时从最早的开始删除。
MAX_TRACES_PER_SESSION = 200
MAX_TRACE_BYTES_PER_SESSION = 64 * 1024 * 1024
# 单条记录超过这个大小时，把其中过长的文字截断后再保存。
MAX_RECORD_BYTES = 4 * 1024 * 1024
TRUNCATED_TEXT_CHARS = 20000

# 改不到的调用方按调用栈里的模块名推断标签；越具体的前缀越靠前。
_MODULE_LABELS: tuple[tuple[str, str, str], ...] = (
    ("qrclaw.memory.compression", "compress", "上下文压缩"),
    ("qrclaw.memory.wiki.selection", "wiki_select", "Wiki 检索选页"),
    ("qrclaw.memory.wiki.lint", "wiki_lint", "Wiki 体检"),
    ("qrclaw.memory.wiki.extraction", "memory_extract", "记忆提取"),
    ("qrclaw.memory.wiki.dream", "dream", "做梦整理"),
    ("qrclaw.server.session_titles", "title", "会话标题"),
    ("qrclaw.tools.web", "web_summary", "网页内容摘要"),
    ("qrclaw.graph.nodes.router", "router", "路由判断"),
    ("qrclaw.graph.nodes.replanner", "replan", "重新规划"),
    ("qrclaw.graph.nodes.react_loop", "react", "ReAct 推理"),
    ("qrclaw.tools", "tool", "工具内部调用"),
)
_DEFAULT_LABEL = ("other", "其他模型调用")
_SKIP_MODULES = ("qrclaw.trace", "qrclaw.llm_service")

_local = threading.local()


# ── 调用方标签 ────────────────────────────────────────────────────────────────

@contextmanager
def caller(code: str, label: str) -> Iterator[None]:
    """标注块内模型调用的来源：code 是固定英文代码，label 是界面显示的中文。"""
    stack = getattr(_local, "labels", None)
    if stack is None:
        stack = _local.labels = []
    stack.append((code, label))
    try:
        yield
    finally:
        stack.pop()


def _infer_caller() -> tuple[str, str]:
    """优先用显式标签，否则沿调用栈找第一个认识的模块。"""
    stack = getattr(_local, "labels", None)
    if stack:
        return stack[-1]
    frame = sys._getframe(1)
    depth = 0
    while frame is not None and depth < 60:
        module = str(frame.f_globals.get("__name__") or "")
        if not module.startswith(_SKIP_MODULES):
            for prefix, code, label in _MODULE_LABELS:
                if module == prefix or module.startswith(prefix + "."):
                    return code, label
        frame = frame.f_back
        depth += 1
    return _DEFAULT_LABEL


# ── 内容清洗 ──────────────────────────────────────────────────────────────────

def _data_url_placeholder(text: str) -> str | None:
    """data:<mime>;base64,... 换成占位文字；不是 data URL 时返回 None。"""
    if not text.startswith("data:"):
        return None
    head = text[:256]
    if ";base64," not in head:
        return None
    mime = head[5:head.find(";")] or "未知类型"
    kind = "图片" if mime.startswith("image/") else "文件"
    return f"[{kind} {mime}，已省略]"


def scrub(value: Any, max_text: int | None = None) -> Any:
    """深拷贝出可 JSON 序列化的副本：去掉 data URL，可选截断过长文字。"""
    if isinstance(value, str):
        placeholder = _data_url_placeholder(value)
        if placeholder is not None:
            return placeholder
        if max_text is not None and len(value) > max_text:
            return value[:max_text] + f"\n…[已截断，原文共 {len(value)} 字]"
        return value
    if isinstance(value, dict):
        return {str(key): scrub(item, max_text) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub(item, max_text) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if hasattr(value, "model_dump"):
        try:
            return scrub(value.model_dump(), max_text)
        except Exception:
            pass
    return str(value)


def _tool_calls(raw: Any) -> list[dict]:
    """把 provider 返回的 ToolCall 列表转成普通字典。"""
    calls = []
    for call in raw or []:
        if isinstance(call, dict):
            function = call.get("function") or {}
            calls.append({"id": call.get("id"), "name": call.get("name") or function.get("name"),
                          "arguments": call.get("arguments") or function.get("arguments") or ""})
        else:
            calls.append({"id": getattr(call, "id", None), "name": getattr(call, "name", None),
                          "arguments": getattr(call, "arguments", "") or ""})
    return calls


# ── 记录 ──────────────────────────────────────────────────────────────────────

@dataclass
class PendingTrace:
    """一次进行中的模型调用：请求快照在调用前拍下，调用后补上返回。"""
    workspace_root: Path
    sessions_dir: Path
    session_id: str
    turn_id: str | None
    code: str
    label: str
    model: str
    request: dict
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="milliseconds"))
    started: float = field(default_factory=time.monotonic)


def _current_target():
    """当前线程绑定的会话与工作空间；不在一次任务运行中时返回 None。"""
    from qrclaw.cancellation import get_cancel_token
    from qrclaw.run_context import get_session, get_workspace
    session, workspace = get_session(), get_workspace()
    if session is None or workspace is None:
        return None
    # 服务端的线程池会复用线程，会话绑定可能是上一次任务留下的；任务运行时总会绑定取消令牌。
    # 命令行在主线程里运行，不绑定令牌。
    if get_cancel_token() is None and threading.current_thread() is not threading.main_thread():
        return None
    return session, workspace


def begin(messages: list[dict] | None, tools: list[dict] | None = None, *, model: str = "",
          json_mode: bool = False, temperature: float | None = None, stream: bool = False,
          response_schema: Any = None) -> PendingTrace | None:
    """在调用模型前拍下请求快照；不需要记录或出错时返回 None。"""
    try:
        target = _current_target()
        if target is None:
            return None
        session, workspace = target
        turn_id = next((message.get("uuid") for message in reversed(session.messages)
                        if message.get("role") == "user"), None)
        code, label = _infer_caller()
        return PendingTrace(
            workspace_root=Path(workspace.root), sessions_dir=Path(workspace.sessions_dir),
            session_id=session.session_id, turn_id=turn_id, code=code, label=label, model=model,
            request={"messages": scrub(list(messages or [])), "tools": scrub(list(tools or [])),
                     "options": {"json_mode": json_mode, "temperature": temperature, "stream": stream},
                     "response_schema": scrub(response_schema)},
        )
    except Exception as exc:
        logger.warning("运行轨迹准备失败，本次调用不记录：%s", exc, exc_info=True)
        return None


def finish(pending: PendingTrace | None, *, content: str | None = None, reasoning_content: str | None = None,
           tool_calls: Any = None, finish_reason: str | None = None, usage: Any = None,
           error: BaseException | None = None) -> None:
    """补上模型返回并落盘；任何异常都只写日志。"""
    if pending is None:
        return
    try:
        def tokens(name: str) -> int:
            raw = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, 0)
            return int(raw or 0) if isinstance(raw, (int, float)) else 0

        record = {
            "created_at": pending.created_at,
            "duration_ms": int((time.monotonic() - pending.started) * 1000),
            "session_id": pending.session_id,
            "turn_id": pending.turn_id,
            "code": pending.code,
            "label": pending.label,
            "model": pending.model,
            "prompt_tokens": tokens("prompt_tokens"),
            "completion_tokens": tokens("completion_tokens"),
            "total_tokens": tokens("total_tokens"),
            "error": (str(error) or type(error).__name__) if error is not None else None,
            **pending.request,
            "response": None if error is not None and content is None else {
                "content": scrub(content or ""),
                "reasoning_content": scrub(reasoning_content) if reasoning_content else None,
                "tool_calls": scrub(_tool_calls(tool_calls)),
                "finish_reason": finish_reason,
            },
        }
        _append(pending, record)
    except Exception as exc:
        logger.warning("运行轨迹保存失败（不影响对话）：%s", exc, exc_info=True)


def finish_response(pending: PendingTrace | None, response: Any) -> None:
    """按 LLMResponse 的字段补上返回。"""
    if pending is None:
        return
    finish(pending, content=getattr(response, "content", None),
           reasoning_content=getattr(response, "reasoning_content", None),
           tool_calls=getattr(response, "tool_calls", None),
           finish_reason=getattr(response, "finish_reason", None),
           usage=response)


def record_structured(code: str, label: str, kwargs: dict, create: Callable[..., T]) -> T:
    """记录 instructor 直连 LiteLLM 的结构化调用（路由、重新规划）；只记 messages 和模型名，不记 API 配置。"""
    with caller(code, label):
        model = kwargs.get("response_model")
        schema = None
        try:
            schema = model.model_json_schema() if model is not None and hasattr(model, "model_json_schema") else None
        except Exception:
            schema = None
        pending = begin(kwargs.get("messages"), model=str(kwargs.get("model") or ""),
                        temperature=kwargs.get("temperature"), response_schema=schema)
    try:
        result = create(**kwargs)
    except BaseException as exc:
        finish(pending, error=exc)
        raise
    if pending is not None:
        try:
            text = result.model_dump_json(indent=2) if hasattr(result, "model_dump_json") else str(result)
        except Exception:
            text = str(result)
        raw = getattr(result, "_raw_response", None)
        finish(pending, content=text, finish_reason="stop", usage=getattr(raw, "usage", None))
    return result


# ── 存储 ──────────────────────────────────────────────────────────────────────

def traces_root(workspace_root: Path) -> Path:
    return Path(workspace_root) / TRACE_DIR_NAME


def session_traces_dir(workspace_root: Path, session_id: str) -> Path:
    """会话的轨迹目录；会话 ID 不能借路径跳出 traces/。"""
    if not isinstance(session_id, str) or not session_id.strip() or session_id != session_id.strip() \
            or any(c in session_id for c in "/\\:\r\n\0") or session_id in (".", ".."):
        raise ValueError(f"无效的会话 ID: {session_id!r}")
    root = traces_root(workspace_root)
    path = root / session_id
    if path.resolve().parent != root.resolve():
        raise ValueError(f"无效的会话 ID: {session_id!r}")
    return path


def _lock(workspace_root: Path, session_id: str) -> FileLock:
    folder = session_traces_dir(workspace_root, session_id)
    folder.parent.mkdir(parents=True, exist_ok=True)
    return FileLock(str(folder.parent / f".{session_id}.lock"))


def _record_file(folder: Path, index: int) -> Path:
    return folder / f"{index:06d}.json"


def _write_text(path: Path, text: str) -> None:
    """写同目录临时文件后整体替换，写到一半失败时原文件不变。"""
    temp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temp.write_text(text, encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _read_index(folder: Path) -> dict:
    try:
        data = json.loads((folder / INDEX_FILE).read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            data.setdefault("next_index", max((item.get("index", -1) for item in data["items"]), default=-1) + 1)
            return data
    except FileNotFoundError:
        pass
    except Exception as exc:
        logger.warning("运行轨迹索引损坏，已重新开始：%s", exc)
    return {"next_index": 0, "items": []}


def _summary(record: dict, size: int) -> dict:
    """列表接口用的轻量摘要，不含正文。"""
    response = record.get("response") or {}
    return {
        "index": record["index"],
        "created_at": record["created_at"],
        "label": record["label"],
        "code": record["code"],
        "model": record["model"],
        "duration_ms": record["duration_ms"],
        "prompt_tokens": record["prompt_tokens"],
        "completion_tokens": record["completion_tokens"],
        "total_tokens": record["total_tokens"],
        "message_count": len(record.get("messages") or []),
        "tool_count": len(record.get("tools") or []),
        "tool_calls": [call.get("name") or "" for call in response.get("tool_calls") or []],
        "turn_id": record.get("turn_id"),
        "error": record.get("error"),
        "size_bytes": size,
    }


def _trim(folder: Path, state: dict) -> None:
    """超过条数或总大小上限时从最早的记录删起，最新一条总是保留。"""
    items = state["items"]
    total = sum(int(item.get("size_bytes") or 0) for item in items)
    while len(items) > 1 and (len(items) > MAX_TRACES_PER_SESSION or total > MAX_TRACE_BYTES_PER_SESSION):
        oldest = items.pop(0)
        total -= int(oldest.get("size_bytes") or 0)
        _record_file(folder, int(oldest["index"])).unlink(missing_ok=True)


def _append(pending: PendingTrace, record: dict) -> None:
    folder = session_traces_dir(pending.workspace_root, pending.session_id)
    with _lock(pending.workspace_root, pending.session_id):
        # 会话已被删除时不再写入，避免删除后又冒出轨迹。
        if not (pending.sessions_dir / f"{pending.session_id}.json").exists():
            return
        folder.mkdir(parents=True, exist_ok=True)
        state = _read_index(folder)
        record = {"index": int(state["next_index"]), **record}
        text = json.dumps(record, ensure_ascii=False)
        if len(text.encode("utf-8")) > MAX_RECORD_BYTES:
            record = {**scrub(record, TRUNCATED_TEXT_CHARS), "truncated": True}
            text = json.dumps(record, ensure_ascii=False)
        size = len(text.encode("utf-8"))
        _write_text(_record_file(folder, record["index"]), text)
        state["items"].append(_summary(record, size))
        state["next_index"] = record["index"] + 1
        _trim(folder, state)
        _write_text(folder / INDEX_FILE, json.dumps(state, ensure_ascii=False))


def list_traces(workspace_root: Path, session_id: str) -> list[dict]:
    """会话的全部轨迹摘要，按调用顺序。"""
    return _read_index(session_traces_dir(workspace_root, session_id))["items"]


def get_trace(workspace_root: Path, session_id: str, index: int) -> dict:
    """单条完整记录；不存在时抛 FileNotFoundError。"""
    folder = session_traces_dir(workspace_root, session_id)
    if index < 0 or not any(item.get("index") == index for item in _read_index(folder)["items"]):
        raise FileNotFoundError("调用记录不存在")
    try:
        return json.loads(_record_file(folder, index).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FileNotFoundError("调用记录不存在") from None


def delete_session_traces(workspace_root: Path, session_id: str) -> None:
    """删除会话的全部轨迹；失败只写日志。"""
    try:
        folder = session_traces_dir(workspace_root, session_id)
        lock = _lock(workspace_root, session_id)
        with lock:
            if folder.exists():
                shutil.rmtree(folder)
        Path(lock.lock_file).unlink(missing_ok=True)
    except Exception as exc:
        logger.warning("删除会话轨迹失败，会话 %s：%s", session_id, exc, exc_info=True)


def delete_turn_traces(workspace_root: Path, session_id: str, message_ids: set[str]) -> None:
    """重写最后一轮时，删掉属于被移除消息的第一条轨迹及其之后的全部轨迹。"""
    try:
        folder = session_traces_dir(workspace_root, session_id)
        if not folder.exists() or not message_ids:
            return
        with _lock(workspace_root, session_id):
            state = _read_index(folder)
            items = state["items"]
            start = next((i for i, item in enumerate(items) if item.get("turn_id") in message_ids), None)
            if start is None:
                return
            for item in items[start:]:
                _record_file(folder, int(item["index"])).unlink(missing_ok=True)
            state["items"] = items[:start]
            _write_text(folder / INDEX_FILE, json.dumps(state, ensure_ascii=False))
    except Exception as exc:
        logger.warning("删除对话轮次轨迹失败，会话 %s：%s", session_id, exc, exc_info=True)
