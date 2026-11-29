"""运行轨迹：记录每次模型调用的完整提示词、返回和用量，并随会话删改清理。"""

import json
from threading import Thread

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from qrclaw import trace
from qrclaw.cancellation import CancelToken, bind_cancel_token
from qrclaw.graph.nodes.react_loop import run_react_loop
from qrclaw.llm_service import LLMService
from qrclaw.memory.context.session import Session
from qrclaw.providers.base import LLMResponse, ToolCall
from qrclaw.run_context import set_session, set_workspace
from qrclaw.server.app import create_app
from qrclaw.workspace import Workspace

TOOLS = [{"type": "function", "function": {"name": "read_file", "description": "读文件", "parameters": {"type": "object"}}}]


class FakeProvider:
    """按顺序返回预设响应，并记下收到的 messages。"""
    _model = "fake-model"

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def chat(self, messages, tools=None, json_mode=False, temperature=None, on_delta=None):
        self.calls.append([dict(message) for message in messages])
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        if on_delta is not None and response.content:
            on_delta(response.content)
        return response


def _reply(text="完成", **usage):
    return LLMResponse(content=text, prompt_tokens=usage.get("p", 10), completion_tokens=usage.get("c", 2),
                       total_tokens=usage.get("p", 10) + usage.get("c", 2))


def _in_run(session, workspace, fn):
    """模拟服务端任务线程：绑定会话、工作空间和取消令牌后执行。"""
    box = {}

    def target():
        set_session(session)
        set_workspace(workspace)
        try:
            with bind_cancel_token(CancelToken()):
                box["result"] = fn()
        except BaseException as exc:
            box["error"] = exc
        finally:
            set_session(None)
            set_workspace(None)

    thread = Thread(target=target)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box.get("result")


def _session(workspace, session_id="chat", text="你好"):
    session = Session(workspace.sessions_dir, session_id=session_id, resume=False)
    session.add({"role": "user", "content": text})
    return session


def _client(workspace):
    return TestClient(create_app(workspace), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))


def test_react_loop_records_every_call_with_full_messages_reply_and_usage(temp_dir):
    workspace = Workspace(_root=temp_dir)
    session = _session(workspace)
    provider = FakeProvider([
        LLMResponse(content="", finish_reason="tool_calls", prompt_tokens=100, completion_tokens=20, total_tokens=120,
                    reasoning_content="先看看文件", tool_calls=[ToolCall(id="c1", name="read_file", arguments='{"path": "a.txt"}')]),
        _reply("文件内容是 hi", p=150, c=8),
    ])
    messages = [{"role": "system", "content": "你是助手"}, {"role": "user", "content": "你好"}]
    result = _in_run(session, workspace, lambda: run_react_loop(
        messages, TOOLS, on_tool_call=lambda name, args: "hi", silent=True, llm_service=LLMService(provider),
        on_delta=lambda _delta: None))
    assert result == "文件内容是 hi"

    items = trace.list_traces(workspace.root, "chat")
    assert [(item["index"], item["label"], item["code"]) for item in items] == [
        (0, "ReAct 第 1 步", "react"), (1, "ReAct 第 2 步", "react")]
    assert items[0]["tool_calls"] == ["read_file"]
    assert (items[0]["prompt_tokens"], items[0]["completion_tokens"], items[0]["total_tokens"]) == (100, 20, 120)
    assert [item["message_count"] for item in items] == [2, 4]
    assert all(item["turn_id"] == session.messages[-1]["uuid"] and item["model"] == "fake-model" for item in items)

    first = trace.get_trace(workspace.root, "chat", 0)
    assert first["messages"] == messages[:2]
    assert first["tools"] == TOOLS
    assert first["response"]["reasoning_content"] == "先看看文件"
    assert first["response"]["tool_calls"] == [{"id": "c1", "name": "read_file", "arguments": '{"path": "a.txt"}'}]
    assert first["options"]["stream"] is True
    second = trace.get_trace(workspace.root, "chat", 1)
    assert [m["role"] for m in second["messages"]] == ["system", "user", "assistant", "tool"]
    assert second["response"]["content"] == "文件内容是 hi"
    # 完整内容不进会话文件。
    assert "你是助手" not in (workspace.sessions_dir / "chat.json").read_text(encoding="utf-8")
    assert not list(workspace.sessions_dir.glob("**/index.json"))


def test_data_urls_are_replaced_and_error_is_recorded(temp_dir):
    workspace = Workspace(_root=temp_dir)
    session = _session(workspace)
    image = "data:image/png;base64," + "A" * 5000
    provider = FakeProvider([RuntimeError("模型不可用")])
    messages = [{"role": "user", "content": [{"type": "text", "text": "看图"},
                                             {"type": "image_url", "image_url": {"url": image}}]}]
    with pytest.raises(RuntimeError):
        _in_run(session, workspace, lambda: LLMService(provider).chat(messages))
    record = trace.get_trace(workspace.root, "chat", 0)
    assert record["messages"][0]["content"][1]["image_url"]["url"] == "[图片 image/png，已省略]"
    assert record["error"] == "模型不可用"
    assert "AAAA" not in json.dumps(record)
    assert messages[0]["content"][1]["image_url"]["url"] == image, "不能改动真正发给模型的消息"


def test_recording_failure_never_breaks_chat(temp_dir, monkeypatch):
    workspace = Workspace(_root=temp_dir)
    session = _session(workspace)

    def broken(*_args, **_kwargs):
        raise OSError("磁盘已满")

    monkeypatch.setattr(trace, "_append", broken)
    response = _in_run(session, workspace, lambda: LLMService(FakeProvider([_reply("好")])).chat([{"role": "user", "content": "x"}]))
    assert response.content == "好"
    monkeypatch.setattr(trace, "_infer_caller", broken)
    response = _in_run(session, workspace, lambda: LLMService(FakeProvider([_reply("仍然好")])).chat([]))
    assert response.content == "仍然好"


def test_unbound_or_stale_threads_are_not_recorded(temp_dir):
    workspace = Workspace(_root=temp_dir)
    session = _session(workspace)
    box = {}

    def stale_pool_thread():
        # 线程池复用的线程可能留着上一次任务的会话绑定，但已不在任务运行中。
        set_session(session)
        set_workspace(workspace)
        box["reply"] = LLMService(FakeProvider([_reply()])).chat([{"role": "user", "content": "标题"}]).content

    def background():
        box["bg"] = LLMService(FakeProvider([_reply()])).chat([{"role": "user", "content": "记忆"}]).content

    for target in (stale_pool_thread, background):
        thread = Thread(target=target)
        thread.start()
        thread.join()
    assert box == {"reply": "完成", "bg": "完成"}
    assert trace.list_traces(workspace.root, "chat") == []


def test_sub_agent_calls_go_to_the_child_session(temp_dir):
    workspace = Workspace(_root=temp_dir)
    _session(workspace, "parent")
    child = _session(workspace, "sub-worker-abc", "子任务")
    sub_workspace = Workspace(agent_id="worker-abc", _root=workspace.root)
    _in_run(child, sub_workspace, lambda: LLMService(FakeProvider([_reply()])).chat([{"role": "user", "content": "子任务"}]))
    assert trace.list_traces(workspace.root, "parent") == []
    assert len(trace.list_traces(workspace.root, "sub-worker-abc")) == 1
    with _client(workspace) as client:
        body = client.get("/v1/sessions/sub-worker-abc/traces").json()
    assert body["total"] == 1 and body["items"][0]["turn_id"] == child.messages[-1]["uuid"]


def test_caller_is_inferred_from_module_name(temp_dir):
    workspace = Workspace(_root=temp_dir)
    session = _session(workspace)
    namespace = {"__name__": "qrclaw.memory.compression.compressor"}
    exec("def compress(llm):\n    return llm.chat([{'role': 'user', 'content': '压缩'}])", namespace)
    _in_run(session, workspace, lambda: namespace["compress"](LLMService(FakeProvider([_reply()]))))
    _in_run(session, workspace, lambda: LLMService(FakeProvider([_reply()])).chat([]))
    items = trace.list_traces(workspace.root, "chat")
    assert [(item["code"], item["label"]) for item in items] == [("compress", "上下文压缩"), ("other", "其他模型调用")]


def test_structured_calls_record_messages_but_not_api_config(temp_dir):
    workspace = Workspace(_root=temp_dir)
    session = _session(workspace)

    class Route(BaseModel):
        route: str

    def create(**kwargs):
        result = Route(route="direct")
        object.__setattr__(result, "_raw_response", type("Raw", (), {"usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}})())
        return result

    kwargs = {"model": "openai/m", "messages": [{"role": "user", "content": "路由？"}], "api_key": "sk-secret",
              "api_base": "http://secret", "temperature": 0.1, "response_model": Route}
    result = _in_run(session, workspace, lambda: trace.record_structured("router", "路由判断", kwargs, create))
    assert result.route == "direct"
    record = trace.get_trace(workspace.root, "chat", 0)
    assert (record["code"], record["label"], record["model"], record["total_tokens"]) == ("router", "路由判断", "openai/m", 10)
    assert json.loads(record["response"]["content"]) == {"route": "direct"}
    assert record["response_schema"]["properties"]["route"]["type"] == "string"
    text = json.dumps(record)
    assert "sk-secret" not in text and "http://secret" not in text


def test_retention_keeps_latest_records(temp_dir, monkeypatch):
    workspace = Workspace(_root=temp_dir)
    session = _session(workspace)
    monkeypatch.setattr(trace, "MAX_TRACES_PER_SESSION", 3)
    llm = LLMService(FakeProvider([_reply(str(i)) for i in range(5)]))
    for _ in range(5):
        _in_run(session, workspace, lambda: llm.chat([{"role": "user", "content": "x"}]))
    folder = trace.session_traces_dir(workspace.root, "chat")
    assert [item["index"] for item in trace.list_traces(workspace.root, "chat")] == [2, 3, 4]
    assert sorted(p.name for p in folder.glob("0*.json")) == ["000002.json", "000003.json", "000004.json"]

    monkeypatch.setattr(trace, "MAX_TRACES_PER_SESSION", 100)
    monkeypatch.setattr(trace, "MAX_TRACE_BYTES_PER_SESSION", 1)
    llm = LLMService(FakeProvider([_reply("新")]))
    _in_run(session, workspace, lambda: llm.chat([{"role": "user", "content": "x"}]))
    assert [item["index"] for item in trace.list_traces(workspace.root, "chat")] == [5], "超出总大小时只留最新一条"


def test_oversized_record_is_truncated(temp_dir, monkeypatch):
    workspace = Workspace(_root=temp_dir)
    session = _session(workspace)
    monkeypatch.setattr(trace, "MAX_RECORD_BYTES", 2000)
    monkeypatch.setattr(trace, "TRUNCATED_TEXT_CHARS", 100)
    _in_run(session, workspace, lambda: LLMService(FakeProvider([_reply()])).chat([{"role": "user", "content": "长" * 5000}]))
    record = trace.get_trace(workspace.root, "chat", 0)
    assert record["truncated"] is True
    assert "已截断，原文共 5000 字" in record["messages"][0]["content"]


def test_trace_api_lists_details_and_returns_404(temp_dir):
    workspace = Workspace(_root=temp_dir)
    session = _session(workspace)
    _in_run(session, workspace, lambda: LLMService(FakeProvider([_reply("回答")])).chat(
        [{"role": "system", "content": "系统提示词"}, {"role": "user", "content": "你好"}], tools=TOOLS))
    with _client(workspace) as client:
        listing = client.get("/v1/sessions/chat/traces").json()
        detail = client.get("/v1/sessions/chat/traces/0").json()
        assert client.get("/v1/sessions/missing/traces").status_code == 404
        assert client.get("/v1/sessions/missing/traces/0").status_code == 404
        assert client.get("/v1/sessions/chat/traces/9").status_code == 404
        assert client.get("/v1/sessions/../traces").status_code == 404
        empty = _session(workspace, "empty")
        assert client.get(f"/v1/sessions/{empty.session_id}/traces").json() == {"items": [], "total": 0}
    assert listing["total"] == 1
    item = listing["items"][0]
    assert set(item) >= {"index", "created_at", "label", "code", "model", "duration_ms", "prompt_tokens",
                         "completion_tokens", "total_tokens", "message_count", "tool_calls", "turn_id", "error"}
    assert "messages" not in item
    assert detail["messages"][0]["content"] == "系统提示词"
    assert detail["tools"] == TOOLS and detail["response"]["content"] == "回答"


def test_deleting_session_removes_its_and_child_traces(temp_dir):
    workspace = Workspace(_root=temp_dir)
    parent = _session(workspace, "parent")
    child = _session(workspace, "sub-worker-del", "子任务")
    parent.add_event({"kind": "subagent", "title": "子任务", "meta": {"child_session_id": child.session_id}})
    for session in (parent, child):
        _in_run(session, workspace, lambda: LLMService(FakeProvider([_reply()])).chat([{"role": "user", "content": "x"}]))
    assert trace.session_traces_dir(workspace.root, "sub-worker-del").exists()
    with _client(workspace) as client:
        assert client.delete("/v1/sessions/parent").status_code == 200
        assert client.get("/v1/sessions/parent/traces").status_code == 404
    for session_id in ("parent", "sub-worker-del"):
        assert not trace.session_traces_dir(workspace.root, session_id).exists()
    assert list(trace.traces_root(workspace.root).iterdir()) == []


def test_rewriting_last_turn_removes_that_turn_and_later_traces(temp_dir):
    workspace = Workspace(_root=temp_dir)
    session = _session(workspace, "parent", "第一轮")
    llm = LLMService(FakeProvider([_reply(str(i)) for i in range(4)]))
    _in_run(session, workspace, lambda: llm.chat([{"role": "user", "content": "第一轮"}]))
    session.add({"role": "assistant", "content": "第一轮回复"})
    session.add({"role": "user", "content": "第二轮"})
    last_id = session.messages[-1]["uuid"]
    child = _session(workspace, "sub-worker-turn", "子任务")
    session.add_event({"kind": "subagent", "title": "子任务", "meta": {"child_session_id": child.session_id}})
    _in_run(child, workspace, lambda: llm.chat([{"role": "user", "content": "子任务"}]))
    for _ in range(2):
        _in_run(session, workspace, lambda: llm.chat([{"role": "user", "content": "第二轮"}]))
    assert [item["turn_id"] == last_id for item in trace.list_traces(workspace.root, "parent")] == [False, True, True]
    with _client(workspace) as client:
        assert client.delete(f"/v1/sessions/parent/messages/{last_id}").status_code == 200
        remaining = client.get("/v1/sessions/parent/traces").json()["items"]
    assert [item["index"] for item in remaining] == [0]
    assert not trace.session_traces_dir(workspace.root, "sub-worker-turn").exists()
    folder = trace.session_traces_dir(workspace.root, "parent")
    assert sorted(p.name for p in folder.glob("0*.json")) == ["000000.json"]
    # 新记录不会复用已删除的序号，界面缓存不会串。
    _in_run(session, workspace, lambda: LLMService(FakeProvider([_reply()])).chat([]))
    assert [item["index"] for item in trace.list_traces(workspace.root, "parent")] == [0, 3]
