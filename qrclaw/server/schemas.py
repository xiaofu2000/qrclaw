from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

MODEL_ID = "qrclaw-agent"

class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant", "tool"] | str
    content: str | list[Any] | None = ""


class ChatCompletionRequest(BaseModel):
    model: str = MODEL_ID
    session_id: str | None = None
    messages: list[ChatMessage] = Field(default_factory=list)
    stream: bool = False
    temperature: float | None = None
    edit_message_id: str | None = Field(default=None, min_length=1)
    plan_enabled: bool | None = Field(default=None, description="是否允许自动规划，省略时使用项目配置")
    attachment_ids: list[str] | None = Field(default=None, description="本条用户消息附带的附件 ID，须先上传到同一会话")


class SessionSummary(BaseModel):
    id: str
    title: str
    message_count: int
    updated_at: str
    run_status: Literal["idle", "queued", "running"] = "idle"
    active_subagents: bool = False
    last_reply_id: str | None = None


class SessionDetail(BaseModel):
    id: str
    title: str = "新对话"
    message_count: int
    updated_at: str
    history_version: int = 0
    run_status: Literal["idle", "queued", "running"] = "idle"
    active_subagents: bool = False
    last_reply_id: str | None = None
    run_error: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    context_tokens: int = 0
    context_limit: int = 0
    compression_threshold: int = 0
    # 增量读取时 messages / events 只含偏移之后的部分；完整读取时偏移为 0。
    event_count: int = 0
    messages_offset: int = 0
    events_offset: int = 0
    messages: list[dict[str, Any]] = Field(default_factory=list)
    events: list[dict[str, Any]] = Field(default_factory=list)


class CreateSessionRequest(BaseModel):
    session_id: str | None = None


class RenameSessionRequest(BaseModel):
    title: str = Field(min_length=1, max_length=80)

