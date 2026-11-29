"""
MessageBuilder —— 角色消息组装器。

会话里的用户消息 content 是字符串，附件只在 attachments 字段里存引用；
发给模型前在这里展开成 content parts，并去掉 attachments 键。
"""
from __future__ import annotations

from typing import Callable

from qrclaw.prompts import ROUTER_SYSTEM_PROMPT, REPLANNER_PROMPT_TEMPLATE

# 把 (用户文字, 附件引用) 展开成 content parts；由上下文管理器绑定工作空间和会话后传入。
AttachmentExpander = Callable[[str, list[dict]], list[dict]]


def build_react_messages(system_prompt: str, session_messages: list[dict],
                         expand_attachments: AttachmentExpander | None = None) -> list[dict]:
    return [{"role": "system", "content": system_prompt},
            *[_model_message(msg, expand_attachments) for msg in session_messages]]


def build_router_messages(session_messages: list[dict], route_instruction: str) -> list[dict]:
    filtered = _filter_for_router(session_messages)
    messages = [{"role": "system", "content": ROUTER_SYSTEM_PROMPT}, *filtered]
    messages.append({"role": "user", "content": route_instruction})
    return messages


def build_replanner_messages(
    goal: str,
    project_path: str,
    past_steps_text: str,
    remaining_steps_text: str,
    replanner_instruction: str = "",
) -> list[dict]:
    prompt = REPLANNER_PROMPT_TEMPLATE.format(
        goal=goal,
        project_path=project_path or "（未指定，请从战报中推断）",
        past_steps=past_steps_text or "（无）",
        remaining_steps=remaining_steps_text or "（无剩余步骤）",
    )
    messages = [{"role": "user", "content": prompt}]
    if replanner_instruction:
        messages.append({"role": "user", "content": replanner_instruction})
    return messages


def _filter_for_router(messages: list[dict]) -> list[dict]:
    filtered = []
    for msg in messages:
        if msg.get("kind") == "execution_report":
            filtered.append(_model_message(msg))
            continue
        role = msg.get("role")
        if role == "user":
            # 路由只判断要不要做计划，附件只写成文字标注，不把图片和文件内容发过去。
            filtered.append(_model_message(msg))
        elif role == "assistant" and not msg.get("tool_calls"):
            filtered.append(msg)
    return filtered


def _model_message(message: dict, expand_attachments: AttachmentExpander | None = None) -> dict:
    if message.get("kind") == "execution_report":
        return {"role": "user", "content": message.get("content", "")}
    if "attachments" not in message:
        return message
    refs = [ref for ref in message.get("attachments") or [] if isinstance(ref, dict)]
    result = {key: value for key, value in message.items() if key != "attachments"}
    if not refs:
        return result
    text = message.get("content") if isinstance(message.get("content"), str) else ""
    if expand_attachments is not None:
        result["content"] = expand_attachments(text, refs)
    else:
        from qrclaw.attachments import attachment_note
        result["content"] = "\n".join(part for part in (text, attachment_note(refs)) if part)
    return result
