from __future__ import annotations

import threading

from qrclaw.config import COMPRESS_THRESHOLD
from qrclaw.logger import get_logger
from qrclaw.memory.compression.compressor import summarize
from qrclaw.memory.context.prompt.builder import build_react_messages, build_router_messages
from qrclaw.memory.context.plan.controller import PlanController
from qrclaw.memory.context.session.session import Session
from qrclaw.memory.context.session.events import SessionEvent
from qrclaw.memory.token_utils import count_messages_tokens
from qrclaw.tools.registry import get_schemas, AgentType
from qrclaw.memory.context.prompt.cache import SystemPromptCache
from qrclaw.prompt_builder import build_system_prompt
from qrclaw.workspace import Workspace

logger = get_logger("qrclaw.memory.context_manager")

_thread_local = threading.local()


def init_context_manager(
    session: Session,
    workspace: Workspace,
    is_sub_agent: bool = False,
) -> "ContextManager":
    ctx = ContextManager(session, workspace, is_sub_agent)
    _thread_local.ctx = ctx
    return ctx


def get_context_manager() -> "ContextManager":
    ctx = getattr(_thread_local, "ctx", None)
    if ctx is None:
        raise RuntimeError("当前线程未初始化 ContextManager，请先调用 init_context_manager()")
    return ctx


class ContextManager:
    """轻门面：只负责串联 session / plan / prompt cache。"""

    def __init__(self, session: Session, workspace: Workspace, is_sub_agent: bool = False):
        self.session = session
        self.workspace = workspace
        self.is_sub_agent = is_sub_agent
        self._lock = threading.Lock()
        self._plan = PlanController()
        self._prompt_cache = SystemPromptCache()
        self._wiki_context = ""

    def set_plan(self, goal: str, steps: list, project_path: str = ""):
        with self._lock:
            self._plan.set_plan(goal, steps, project_path)

    def set_wiki_context(self, wiki_context: str) -> None:
        """本轮已读取正文保留到最终答复，避免结束计划后去重却找不到旧正文。"""
        with self._lock:
            if self._plan.state is None:
                return
            self._plan.set_wiki_context(wiki_context)
            self._wiki_context = wiki_context
        if wiki_context:
            self.invalidate_cache()

    def add_step_result(self, result) -> None:
        with self._lock:
            self._plan.add_step_result(result)

    def update_remaining(self, steps: list):
        with self._lock:
            self._plan.update_remaining(steps)

    def clear_plan(self):
        with self._lock:
            self._plan.clear()
        self.invalidate_cache()

    @property
    def plan_state(self):
        return self._plan.state

    def invalidate_cache(self) -> None:
        self._prompt_cache.invalidate()

    def _get_system_prompt(self) -> str:
        cached = self._prompt_cache.get()
        if cached is not None:
            return cached

        with self._lock:
            wiki_context = self._wiki_context

        prompt = build_system_prompt(
            heartbeat_file=self.workspace.heartbeat_file,
            is_sub_agent=self.is_sub_agent,
            agent_file=self.workspace.agent_file,
            skills_dir=self.workspace.skills_dir,
            memory_dir=self.workspace.memory_dir,
            wiki_context=wiki_context,
        )
        self._prompt_cache.set(prompt)
        tools = get_schemas(AgentType.SUB if self.is_sub_agent else AgentType.MAIN)
        overhead = count_messages_tokens([{"role": "system", "content": prompt}], tools=tools) - count_messages_tokens([])
        self.session.set_context_overhead(overhead)
        return prompt

    def build_messages(self, role: str, **kwargs) -> list[dict]:
        if role == "react":
            return build_react_messages(self._get_system_prompt(), self.session.messages,
                                        expand_attachments=self._expand_attachments)
        if role == "router":
            return build_router_messages(self.session.messages, kwargs["route_instruction"])
        if role == "replanner":
            return self._plan.build_replanner_messages(**kwargs)
        raise ValueError(f"未知 role: {role}")

    def _expand_attachments(self, text: str, refs: list[dict]) -> list[dict]:
        """读取本会话的附件文件，转成发给模型的 content parts。"""
        from qrclaw.attachments import model_content
        return model_content(self.workspace, self.session.session_id, text, refs)

    def compress_if_needed(self):
        """超过上下文阈值时压缩历史，并保存可续接的进度事件。"""
        self._get_system_prompt()
        session = self.session
        before = session.context_tokens
        if before <= COMPRESS_THRESHOLD:
            return
        session.add_event(SessionEvent(kind="compression", title="上下文压缩中",
            content="正在整理较早的对话，保留近期消息。",
            meta={"state": "started", "before_tokens": before}))
        try:
            changed = summarize(session)
            self.invalidate_cache()
            session.add_event(SessionEvent(kind="compression", title="上下文压缩完成" if changed else "上下文未压缩",
                content="较早的对话已整理为摘要。" if changed else "没有可压缩的旧消息。",
                meta={"state": "completed" if changed else "skipped", "before_tokens": before,
                      "after_tokens": session.context_tokens, "after_message_count": len(session.messages),
                      "history_version": session.history_version}))
        except Exception:
            session.add_event(SessionEvent(kind="compression", title="上下文压缩失败",
                content="历史消息已保留，请稍后重试。", meta={"state": "failed", "before_tokens": before}))
            raise
