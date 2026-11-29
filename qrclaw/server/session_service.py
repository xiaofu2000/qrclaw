from __future__ import annotations

from datetime import datetime
import hashlib
from pathlib import Path
from typing import Any
from filelock import FileLock

from qrclaw import trace
from qrclaw.memory.context.session import Session, delete_session, list_sessions
from qrclaw.memory.context.session.session import latest_reply_id
from qrclaw.workspace import Workspace
from qrclaw.config import _MODEL_MAX_TOKENS, COMPRESS_THRESHOLD


# Session 没有公开文件路径和重新读取的接口，服务端对其私有成员的访问只集中在下面两个函数。
def session_file(session: Session) -> Path:
    """会话的持久化文件；文件不存在表示会话尚未保存或已删除。"""
    return session._path


def reload_session(session: Session, *, strict: bool = False) -> None:
    """从磁盘重新读取会话内容；strict 时文件损坏直接报错。"""
    session._load(strict=strict)


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class SessionService:
    """管理会话及绑定的记忆来源，删改中断后继续完成已持久化的操作。"""

    def __init__(self, workspace: Workspace):
        """会话和 Wiki 使用同一工作空间。"""
        self.workspace = workspace

    def list_sessions(self) -> list[dict[str, Any]]:
        return list_sessions(self.workspace.sessions_dir)

    def get_session(self, session_id: str) -> Session:
        self.recover_session_changes(session_id)
        return Session(sessions_dir=self.workspace.sessions_dir, session_id=session_id)

    def get_saved_session(self, session_id: str) -> Session:
        """读取已保存的会话；文件不存在时抛 FileNotFoundError。"""
        session = self.get_session(session_id)
        if not session_file(session).exists():
            raise FileNotFoundError("会话不存在")
        return session

    def create_session(self, session_id: str | None = None) -> Session:
        if session_id is not None:
            self.recover_session_changes(session_id)
        session = Session(
            sessions_dir=self.workspace.sessions_dir,
            session_id=session_id or None,
            resume=False,
        )
        session.ensure_saved()
        return session

    def delete_session(self, session_id: str) -> bool:
        """删除父会话时一并清理其隐藏的子任务会话。"""
        parent = self.get_session(session_id)
        from qrclaw.agent import stop_memory_extractions
        from qrclaw.memory.wiki.extraction import ExtractionIndexer
        stop_memory_extractions(self.workspace, session_id)
        indexer = ExtractionIndexer(self.workspace.memory_dir, session_id)
        with indexer.lock:
            def before_delete():
                """撤销和删除意图落盘失败时，保留原聊天文件。"""
                reload_session(parent, strict=True)
                children = {child_id for event in parent.events if event.get("kind") == "subagent"
                            if (child_id := (event.get("meta") or {}).get("child_session_id"))}
                self._record_change(parent, None, None, children)
            deleted = delete_session(session_id, self.workspace.sessions_dir, before_delete=before_delete)
        if deleted:
            self.recover_session_changes(session_id)
            from qrclaw.attachments import delete_session_attachments
            delete_session_attachments(self.workspace, session_id)
            from qrclaw.memory.wiki import WikiMemory
            WikiMemory.for_workspace(self.workspace.memory_dir).provenance.compact(self.workspace.sessions_dir)
        # 运行轨迹含完整提示词；会话文件已不在时也清掉残留（子会话的轨迹在续接删改时清理）。
        trace.delete_session_traces(self.workspace.root, session_id)
        return deleted

    def rewrite_latest_user_turn(self, session: Session, message_id: str, content: str | None) -> None:
        """重写最后一轮消息，并清理被移除的子 Agent 会话。"""
        from qrclaw.agent import get_memory_integration
        self.recover_session_changes(session.session_id)
        integration = get_memory_integration(self.workspace, session)
        # 与后台页面保存共用短锁，避免来源校验与消息删改之间出现空隙。
        with integration.extractor.indexer.lock:
            session.rewrite_latest_user_turn(message_id, content,
                before_save=lambda text, removed, children: self._record_change(session, text, removed, children))
        self.recover_session_changes(session.session_id)

    def _record_change(self, session: Session, replacement: str | None, message_ids: set[str] | None, children: set[str]) -> None:
        """调用方持会话文件锁；来源撤销与待完成操作在同一状态文件中原子落盘。"""
        from qrclaw.memory.wiki import WikiMemory
        change = {"expected_hash": _digest(session_file(session).read_bytes()),
                  "replacement": replacement, "message_ids": sorted(message_ids) if message_ids is not None else None,
                  "children": sorted(children)}
        WikiMemory.for_workspace(self.workspace.memory_dir).provenance.invalidate(
            session.session_id, message_ids, session_change=change)

    def recover_session_changes(self, session_id: str | None = None) -> None:
        """续接删改及来源进度；文件已另行变化时明确报错，禁止覆盖新聊天。"""
        from qrclaw.agent import get_memory_integration
        from qrclaw.memory.wiki import WikiMemory
        from qrclaw.memory.wiki.extraction import ExtractionIndexer
        from qrclaw.memory.wiki.index import atomic_write
        wiki = WikiMemory.for_workspace(self.workspace.memory_dir)
        with wiki._lock:
            pending = wiki.provenance.read()["session_changes"]
        for current_id, change in pending.items():
            if session_id is not None and current_id != session_id:
                continue
            session = Session(self.workspace.sessions_dir, current_id)
            path = session_file(session)
            replacement = change["replacement"]
            integration = get_memory_integration(self.workspace, session) if replacement is not None else None
            indexer = integration.extractor.indexer if integration is not None else ExtractionIndexer(self.workspace.memory_dir, current_id)
            with indexer.lock:
                with wiki._lock:
                    if wiki.provenance.read()["session_changes"].get(current_id) != change:
                        continue
                with FileLock(f"{path}.lock"):
                    current_hash = _digest(path.read_bytes()) if path.exists() else None
                    replacement_hash = _digest(replacement.encode()) if replacement is not None else None
                    if current_hash == change["expected_hash"]:
                        if replacement is None:
                            path.unlink()
                        else:
                            atomic_write(path, replacement)
                    elif current_hash != replacement_hash:
                        raise RuntimeError("会话在未完成的删改期间发生变化，已保留文件，请检查来源恢复记录")
                for child_id in change["children"]:
                    delete_session(child_id, self.workspace.sessions_dir)
                    trace.delete_session_traces(self.workspace.root, child_id)
                # 被删改的内容不应再能从运行轨迹里读到。
                if replacement is None:
                    trace.delete_session_traces(self.workspace.root, current_id)
                else:
                    trace.delete_turn_traces(self.workspace.root, current_id, set(change["message_ids"] or ()))
                if replacement is None:
                    indexer.discard()
                else:
                    reload_session(session, strict=True)
                    integration.extractor.discard_messages(set(change["message_ids"]))
                with wiki._lock:
                    state = wiki.provenance.read()
                    state["session_changes"].pop(current_id, None)
                    wiki.provenance.write(state)
                    if replacement is not None:
                        integration.extractor.collect(session.messages)
            wiki.repair_worker.resume()

    @staticmethod
    def describe_session(session: Session, *, messages_from: int = 0, events_from: int = 0,
                         history_version: int | None = None) -> dict[str, Any]:
        """返回会话详情；客户端已有同一历史版本的前段时，只返回新增的消息和事件。

        版本不同（压缩、编辑或删除改写了历史）或偏移超出现有长度时返回完整内容，
        由 messages_offset / events_offset 告诉客户端从哪里开始拼接。
        """
        incremental = history_version is not None and history_version == session.history_version \
            and 0 <= messages_from <= len(session.messages) and 0 <= events_from <= len(session.events)
        messages_offset = messages_from if incremental else 0
        events_offset = events_from if incremental else 0
        path = session_file(session)
        updated_at = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M") if path.exists() else ""
        return {
            "id": session.session_id,
            "title": session.title or next((" ".join(message["content"].split())[:48]
                for message in session.messages if message.get("role") == "user"
                and isinstance(message.get("content"), str)), "新对话"),
            "history_version": session.history_version,
            "message_count": len(session.messages),
            "last_reply_id": latest_reply_id(session.messages, session.history_version),
            "updated_at": updated_at,
            "prompt_tokens": session.usage["prompt_tokens"],
            "completion_tokens": session.usage["completion_tokens"],
            "total_tokens": session.usage["total_tokens"],
            "context_tokens": session.context_tokens,
            "context_limit": _MODEL_MAX_TOKENS,
            "compression_threshold": COMPRESS_THRESHOLD,
            "event_count": len(session.events),
            "messages_offset": messages_offset,
            "events_offset": events_offset,
            "messages": session.messages[messages_offset:],
            "events": session.events[events_offset:],
        }

