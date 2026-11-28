"""做梦 Agent 的过程记录：开局上下文（系统提示词、任务、可用工具）和每一步的 token 用量，供界面回看。"""
import json
import time

from qrclaw.memory.wiki import WikiMemory
from qrclaw.memory.wiki.dream_agent import run_agent
from qrclaw.providers.base import LLMResponse, ToolCall
from qrclaw.tools import dream_tools
from qrclaw.tools.registry import AgentType


def call(tool, **arguments):
    return ToolCall(id=f"call-{tool}-{time.monotonic_ns()}", name=tool, arguments=json.dumps(arguments, ensure_ascii=False))


class FakeLLM:
    """按顺序返回剧本里的响应；每次调用前可以检查当时磁盘上的过程记录。"""

    def __init__(self, responses, before_chat=None):
        self.responses = list(responses)
        self.before_chat = before_chat
        self.calls = 0

    def chat(self, messages, tools=None, **_):
        if self.before_chat:
            self.before_chat(self.calls)
        self.calls += 1
        return self.responses.pop(0)


def run(tmp_path, llm, *, role=AgentType.DREAM_ORGANIZER, max_steps=5, cancel=lambda: False):
    pages = tmp_path / "pages"
    pages.mkdir(exist_ok=True)
    record = tmp_path / "steps" / "organizer.json"
    record.parent.mkdir(exist_ok=True)
    result = run_agent(llm=llm, role=role, system_prompt="你是**整理员**。", task="整理全部页面",
                       context=dream_tools.DreamToolContext(pages_dir=pages), max_steps=max_steps,
                       record_path=record, should_cancel=cancel)
    return result, json.loads(record.read_text(encoding="utf-8"))


def test_record_keeps_system_prompt_tools_and_per_step_usage(tmp_path):
    llm = FakeLLM([
        LLMResponse(content="先看看有哪些页面", tool_calls=[call("memory_list")], prompt_tokens=120, completion_tokens=8,
                    reasoning_content="需要先列出页面"),
        LLMResponse(content="没有需要整理的内容。", prompt_tokens=200, completion_tokens=12),
    ])
    result, record = run(tmp_path, llm)
    assert result.status == "done"
    assert record["system_prompt"] == "你是**整理员**。"
    assert record["task"] == "整理全部页面"
    assert record["max_steps"] == 5
    assert "memory_mark_merged" in record["available_tools"] and "transcript_read" not in record["available_tools"]
    assert record["available_tools"] == sorted(record["available_tools"])
    first, second = record["steps"]
    assert first["usage"] == {"input_tokens": 120, "output_tokens": 8}
    assert first["reasoning"] == "需要先列出页面"
    assert first["tools"][0]["name"] == "memory_list"
    assert second["usage"] == {"input_tokens": 200, "output_tokens": 12}
    assert "reasoning" not in second
    # 每步用量加起来就是整个 Agent 的用量。
    assert record["usage"] == {"input_tokens": 320, "output_tokens": 20}
    assert record["status"] == "done" and record["summary"] == "没有需要整理的内容。"


def test_record_exists_before_first_step_finishes(tmp_path):
    """第一步还在等模型时，过程记录里已经有开局上下文，状态为运行中、还没有步骤。"""
    seen = []
    path = tmp_path / "steps" / "organizer.json"

    def before_chat(index):
        seen.append(json.loads(path.read_text(encoding="utf-8")))

    _, record = run(tmp_path, FakeLLM([LLMResponse(content="完成")], before_chat=before_chat))
    assert seen[0]["status"] == "running"
    assert seen[0]["steps"] == []
    assert seen[0]["system_prompt"] == "你是**整理员**。"
    assert record["status"] == "done" and len(record["steps"]) == 1


def test_missing_token_counts_are_recorded_as_zero(tmp_path):
    response = LLMResponse(content="完成")
    response.prompt_tokens = None
    response.completion_tokens = None
    _, record = run(tmp_path, FakeLLM([response]))
    assert record["steps"][0]["usage"] == {"input_tokens": 0, "output_tokens": 0}


def test_canceled_before_first_step_keeps_context(tmp_path):
    llm = FakeLLM([])
    result, record = run(tmp_path, llm, cancel=lambda: True)
    assert result.status == "canceled" and llm.calls == 0
    assert record["status"] == "canceled" and record["steps"] == []
    assert record["system_prompt"] == "你是**整理员**。"


def test_dream_steps_endpoint_returns_new_fields(tmp_path):
    """经工作流跑完后，steps() 读出的记录里带着系统提示词和每步用量。"""
    memory = WikiMemory.for_workspace(tmp_path / "memory")
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (sessions / "s1.json").write_text(json.dumps({"title": "注释语言", "messages": [
        {"uuid": "a", "role": "user", "content": "以后代码注释都用中文"}]}, ensure_ascii=False), encoding="utf-8")

    class Done:
        def chat(self, messages, tools=None, **_):
            return LLMResponse(content="完成", prompt_tokens=30, completion_tokens=4)

    memory.dreams.llm = Done()
    try:
        dream = memory.dreams.start(["s1"], background=False)
        finished = memory.dreams.run(dream["id"])
        assert finished["status"] == "completed"
        for agent, marker in (("analyzer-01", "分析员"), ("organizer", "整理员")):
            record = memory.dreams.steps(dream["id"], agent)
            assert marker in record["system_prompt"]
            assert record["steps"][0]["usage"] == {"input_tokens": 30, "output_tokens": 4}
        assert finished["usage"] == {"input_tokens": 60, "output_tokens": 8}
    finally:
        memory.repair_worker.close()
