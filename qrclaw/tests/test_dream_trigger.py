"""在对话里触发记忆整理：start_memory_dream 工具、候选会话排除正在运行的会话、trigger 字段。"""
from __future__ import annotations

import json
import os
import threading
import time
from unittest.mock import MagicMock

import pytest

from qrclaw import run_context
from qrclaw.cancellation import register_session_token, unregister_session_token
from qrclaw.memory.wiki import WikiMemory
from qrclaw.memory.wiki.extraction.config import ExtractionConfig
from qrclaw.memory.wiki.extraction.schemas import ConsolidatePageSchema
from qrclaw.tools.registry import AgentType, execute, get_schemas
from qrclaw.workspace import Workspace


@pytest.fixture
def env(tmp_path, monkeypatch):
    """一个工作空间，做梦的后台运行被替换成可控的假函数（不调模型）。"""
    workspace = Workspace(_root=tmp_path)
    memory = WikiMemory.for_workspace(workspace.memory_dir)
    worker = memory.repair_worker
    monkeypatch.setattr(worker, "resume", lambda: None)
    worker.config = ExtractionConfig(idle_seconds=0, cooldown_seconds=0)
    worker.runner.llm_analyzer = MagicMock()
    worker.runner.llm_analyzer.consolidate.return_value = ConsolidatePageSchema(content="重建", tags=[], related=[])

    release = threading.Event()
    ran = []

    def fake_run(dream_id):
        ran.append(dream_id)
        release.wait(5)
        return memory.dreams._update(dream_id, status="completed", stage="done")
    monkeypatch.setattr(memory.dreams, "run", fake_run)

    previous = run_context.get_workspace()
    run_context.set_workspace(workspace)
    yield workspace, memory, release, ran
    release.set()
    for thread in list(memory.dreams._threads.values()):
        thread.join(timeout=5)
    run_context.set_workspace(previous)
    worker.close()


def write_session(workspace, session_id, text, age_days=0):
    path = workspace.sessions_dir / f"{session_id}.json"
    path.write_text(json.dumps({"title": "", "messages": [{"uuid": session_id, "role": "user", "content": text}]},
                               ensure_ascii=False), encoding="utf-8")
    stamp = time.time() - age_days * 86400
    os.utime(path, (stamp, stamp))


def tool(instructions=""):
    return execute("start_memory_dream", json.dumps({"instructions": instructions}, ensure_ascii=False))


def test_tool_is_only_visible_to_main_agent():
    assert "start_memory_dream" in {s["function"]["name"] for s in get_schemas(AgentType.MAIN)}
    for agent in (AgentType.SUB, AgentType.DREAM_ANALYZER, AgentType.DREAM_ORGANIZER):
        assert "start_memory_dream" not in {s["function"]["name"] for s in get_schemas(agent)}
    description = next(s for s in get_schemas(AgentType.MAIN) if s["function"]["name"] == "start_memory_dream")
    assert "整理一下记忆" in description["function"]["description"]


def test_tool_starts_dream_in_background_and_returns_immediately(env):
    workspace, memory, release, ran = env
    write_session(workspace, "旧对话", "以后都用中文回答")
    write_session(workspace, "当前对话", "整理一下记忆")
    token = register_session_token(workspace.sessions_dir, "当前对话")
    try:
        text = tool("重点合并重复页面")
    finally:
        unregister_session_token(workspace.sessions_dir, "当前对话", token)

    assert text.startswith("已在后台开始整理记忆") and "记忆库 → 整理记忆" in text and "确认" in text
    dream = memory.dreams.active()
    assert dream is not None, "工具不等整理做完就返回"
    detail = memory.dreams.get(dream["id"])
    assert detail["trigger"] == "chat" and dream["trigger"] == "chat"
    assert detail["instructions"] == "重点合并重复页面"
    assert [s["id"] for s in detail["sessions"]] == ["旧对话"], "正在运行的当前会话不参与整理"

    # 已有整理在跑：不开始新的，说明原因
    again = tool()
    assert again.startswith("没有开始新的整理") and "正在进行" in again
    release.set()
    memory.dreams._threads[dream["id"]].join(timeout=5)
    assert memory.dreams.get(dream["id"])["status"] == "completed"


def test_tool_explains_when_only_the_running_session_exists(env):
    workspace, memory, _, ran = env
    write_session(workspace, "当前对话", "整理一下记忆")
    token = register_session_token(workspace.sessions_dir, "当前对话")
    try:
        assert memory.dreams.candidates() == []
        text = tool()
    finally:
        unregister_session_token(workspace.sessions_dir, "当前对话", token)
    assert text.startswith("没有开始整理") and "当前这个" in text
    assert ran == [] and memory.dreams.list() == []
    # 会话结束后又是候选了
    assert [c["id"] for c in memory.dreams.candidates()] == ["当前对话"]


def test_start_records_trigger_and_rejects_unknown(env):
    workspace, memory, release, _ = env
    write_session(workspace, "s1", "你好")
    with pytest.raises(ValueError):
        memory.dreams.start(None, trigger="cron")
    release.set()
    dream = memory.dreams.start(None, background=False)
    assert dream["trigger"] == "manual"
    assert memory.dreams.list()[0]["trigger"] == "manual"

    # 旧版本没有 trigger 字段的记录按手动处理
    path = memory.dreams.root / dream["id"] / "dream.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw.pop("trigger")
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    assert memory.dreams.get(dream["id"])["trigger"] == "manual"
    assert memory.dreams.list()[0]["trigger"] == "manual"


def test_tool_explains_when_the_store_is_too_large(env, monkeypatch):
    """记忆库太大：如实说明原因，不说成「正在进行的对话不会被整理」。"""
    import qrclaw.config as config_module
    workspace, memory, _, ran = env
    write_session(workspace, "旧对话", "以后都用中文回答")
    memory.save_page("偏好", "回答用中文" * 50, description="用户偏好")
    monkeypatch.setattr(config_module.settings.memory, "dream_max_context_ratio", 0.0001)
    monkeypatch.setattr(config_module.settings.llm, "max_tokens", 10000)
    reason = memory.dreams.preflight()["messages"][0]
    text = tool()
    assert text == f"没有开始整理：{reason}"
    assert "记忆库太大" in text and "正在进行的对话" not in text
    assert ran == [] and memory.dreams.list() == []
