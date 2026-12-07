"""
run_context.py —— 当前线程的运行上下文（会话、工作空间、agent 深度、记忆节点）

工具层、图节点和记忆层只从这里读取「当前是谁在运行」，不再反向依赖 agent 入口。
每个线程（主 agent / 子 agent）各自一份，互不串用。
"""
from __future__ import annotations

import threading
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from qrclaw.graph.nodes.memory_extraction import MemoryExtractionNode
    from qrclaw.memory.context.session import Session
    from qrclaw.workspace import Workspace

_thread_local = threading.local()


def set_session(session: "Session | None") -> None:
    _thread_local.session = session


def get_session() -> "Session | None":
    return getattr(_thread_local, "session", None)


def set_workspace(workspace: "Workspace | None") -> None:
    _thread_local.workspace = workspace


def get_workspace() -> "Workspace | None":
    return getattr(_thread_local, "workspace", None)


def set_agent_depth(depth: int) -> None:
    _thread_local.agent_depth = depth


def get_agent_depth() -> int:
    return getattr(_thread_local, "agent_depth", 0)


def is_sub_agent() -> bool:
    return get_agent_depth() > 0


def register_extractor(extractor: "MemoryExtractionNode | None") -> None:
    """注册当前线程的记忆节点，供工具层调用。"""
    _thread_local.extractor = extractor


def get_extractor() -> "MemoryExtractionNode | None":
    """工具层获取当前线程的记忆节点。"""
    return getattr(_thread_local, "extractor", None)
