"""记忆整理（做梦）里跑一个 Agent 的轻量工具循环。

不走主 Agent 的运行流程：那条路会挂上记忆提取、MCP、路由和计划模式，
做梦自己的对话会被当成新对话写进记忆，形成自我循环。这里只做最基本的事：
调模型 → 执行它要的工具 → 把结果交回去，直到它不再调用工具或步数用完。
每一步都写进过程记录，供界面回看。
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Callable

from qrclaw.memory.context.message_codec import assistant_response_to_message, tool_result_to_message
from qrclaw.logger import get_logger
from qrclaw.memory.fileio import atomic_write_json
from qrclaw.tools import dream_tools
from qrclaw.tools.registry import execute, get_schemas

logger = get_logger("qrclaw.memory.wiki.dream_agent")
# 过程记录里单条工具结果最多保留的字符数；完整结果仍然交给模型。
RECORD_LIMIT = 4000


class DreamCanceled(Exception):
    """用户取消了这次做梦。"""


@dataclass
class AgentRun:
    """一个 Agent 的运行结果。"""
    status: str = "running"          # done | max_steps | failed | canceled
    steps: int = 0
    summary: str = ""
    error: str | None = None
    usage: dict = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0})
    changes: list[dict] = field(default_factory=list)


def run_agent(*, llm, role: str, system_prompt: str, task: str, context: dream_tools.DreamToolContext,
              max_steps: int, record_path: Path, should_cancel: Callable[[], bool] = lambda: False,
              on_step: Callable[[AgentRun], None] = lambda run: None) -> AgentRun:
    """跑一个 Agent，直到它给出最终回复、步数用完、出错或被取消。"""
    schemas = get_schemas(role)
    allowed = {schema["function"]["name"] for schema in schemas}
    messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": task}]
    # 过程记录：模型开局看到的全部上下文（系统提示词 + 任务说明）、它能用的工具，以及之后的每一步。
    record = {"role": role, "status": "running", "system_prompt": system_prompt, "task": task,
              "available_tools": sorted(allowed), "max_steps": max_steps, "steps": []}
    run = AgentRun()
    dream_tools.set_context(context)
    try:
        # 先写一份只有开局上下文的记录，第一步还在等模型时界面就能看到它拿到了什么。
        atomic_write_json(record_path, record)
        while run.steps < max_steps:
            if should_cancel():
                raise DreamCanceled()
            response = llm.chat(messages, tools=schemas)
            run.steps += 1
            usage = {"input_tokens": response.prompt_tokens or 0, "output_tokens": response.completion_tokens or 0}
            run.usage["input_tokens"] += usage["input_tokens"]
            run.usage["output_tokens"] += usage["output_tokens"]
            messages.append(assistant_response_to_message(response))
            step = {"index": run.steps, "content": response.content or "", "tools": [], "usage": usage}
            if response.reasoning_content:
                step["reasoning"] = response.reasoning_content
            record["steps"].append(step)
            if not response.tool_calls:
                run.status, run.summary = "done", (response.content or "").strip()
                break
            for call in response.tool_calls:
                result = execute(call.name, call.arguments) if call.name in allowed else f"错误：你没有工具 {call.name}"
                messages.append(tool_result_to_message(call.id, result))
                step["tools"].append({"name": call.name, "arguments": _arguments(call.arguments),
                                      "result": result if len(result) <= RECORD_LIMIT else result[:RECORD_LIMIT] + "…（已截断）"})
            atomic_write_json(record_path, record)
            on_step(run)
        else:
            run.status, run.summary = "max_steps", f"达到 {max_steps} 步上限，没有完成。"
    except DreamCanceled:
        run.status, run.summary = "canceled", "已取消。"
    except Exception as exc:
        logger.warning("做梦 Agent（%s）运行失败：%s", role, exc, exc_info=True)
        run.status, run.error = "failed", str(exc)
    finally:
        dream_tools.set_context(None)
        run.changes = list(context.changes)
        record.update(status=run.status, summary=run.summary, error=run.error, usage=run.usage, changes=run.changes)
        atomic_write_json(record_path, record)
    return run


def _arguments(text: str):
    """过程记录里展示工具参数；不是合法 JSON 就原样保存。"""
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return text
