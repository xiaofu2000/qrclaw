"""对话附件：上传校验、存储位置、发给模型的格式、上下文估算与清理。全部使用假模型，不调用真实服务。"""

import base64
import json
from io import StringIO
from unittest.mock import patch

from fastapi.testclient import TestClient
from rich.console import Console

from qrclaw import attachments
from qrclaw.graph.nodes.react_loop import ReactLoopNode
from qrclaw.memory.compression import compressor
from qrclaw.memory.context.prompt.builder import build_router_messages
from qrclaw.memory.context.runtime.manager import init_context_manager
from qrclaw.memory.context.session import Session
from qrclaw.memory.token_utils import count_messages_tokens
from qrclaw.providers.base import LLMResponse
from qrclaw.server.app import create_app
from qrclaw.workspace import Workspace

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(64)) * 4
JPEG = b"\xff\xd8\xff\xe0" + b"\x01" * 200


def _client(workspace):
    return TestClient(create_app(workspace), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))


def _upload(client, session_id, name, data, mime="application/octet-stream"):
    return client.post(f"/v1/sessions/{session_id}/files", params={"name": name}, content=data,
                       headers={"Content-Type": mime})


def _session(workspace, session_id="chat"):
    session = Session(workspace.sessions_dir, session_id=session_id, resume=False)
    session.ensure_saved()
    return session


def test_upload_image_and_text_then_read_back(temp_dir):
    """图片按魔数识别类型，文本按 UTF-8 判断；读取接口原样返回内容，文本固定为 text/plain。"""
    workspace = Workspace(_root=temp_dir)
    _session(workspace)
    with _client(workspace) as client:
        image = _upload(client, "chat", "photo.PNG", PNG, "image/png")
        text = _upload(client, "chat", "笔记.md", "# 标题\n内容".encode(), "text/markdown")
        assert image.status_code == 200, image.text
        assert text.status_code == 200, text.text
        image_ref, text_ref = image.json(), text.json()
        assert set(image_ref) == {"id", "name", "mime", "size", "kind"}
        assert (image_ref["kind"], image_ref["mime"], image_ref["size"], image_ref["name"]) == ("image", "image/png", len(PNG), "photo.PNG")
        assert (text_ref["kind"], text_ref["name"]) == ("text", "笔记.md")
        # 声明的类型不可信，按内容识别。
        assert _upload(client, "chat", "a.jpg", JPEG, "image/png").json()["mime"] == "image/jpeg"

        got = client.get(f"/v1/sessions/chat/files/{image_ref['id']}")
        assert got.status_code == 200 and got.content == PNG
        assert got.headers["content-type"] == "image/png"
        assert got.headers["x-content-type-options"] == "nosniff"
        got_text = client.get(f"/v1/sessions/chat/files/{text_ref['id']}")
        assert got_text.text == "# 标题\n内容"
        assert got_text.headers["content-type"].startswith("text/plain")
        assert client.get(f"/v1/sessions/chat/files/{'0' * 32}").status_code == 404

    # 附件放在 uploads/<会话 ID>/ 下，不进入 sessions/（那里的 *.json 都会被当成会话）。
    assert (temp_dir / "uploads" / "chat" / f"{image_ref['id']}.bin").read_bytes() == PNG
    assert [path.name for path in workspace.sessions_dir.glob("*.json")] == ["chat.json"]


def test_upload_rejects_unsupported_oversized_and_fake_images(temp_dir, monkeypatch):
    """不支持的类型、假冒扩展名的图片、二进制、空文件、超大文件都被拒绝，并给出中文原因。"""
    workspace = Workspace(_root=temp_dir)
    _session(workspace)
    monkeypatch.setattr(attachments, "MAX_FILE_BYTES", 1024)
    with _client(workspace) as client:
        cases = {
            "报告.pdf": (b"%PDF-1.7\n...", "application/pdf", "PDF"),
            "表格.xlsx": (b"PK\x03\x04" + b"\x00" * 30, "application/octet-stream", "压缩包或 Office"),
            "fake.png": (b"not really a png", "image/png", "不是有效的"),
            "fake.txt": (b"hello", "image/jpeg", "不是有效的"),
            "data.bin": (b"\xff\xfe\x00\x81\x82", "application/octet-stream", "UTF-8"),
            "nul.txt": (b"a\x00b", "text/plain", "二进制"),
            "empty.txt": (b"", "text/plain", "空的"),
        }
        for name, (data, mime, reason) in cases.items():
            response = _upload(client, "chat", name, data, mime)
            assert response.status_code == 400, name
            assert reason in response.json()["detail"], (name, response.json())
        too_big = _upload(client, "chat", "big.txt", b"a" * 2048, "text/plain")
        assert too_big.status_code == 413
        assert "MB" in too_big.json()["detail"]

        def chunks():
            """没有 Content-Length 的分块上传，也要在读取过程中拦下。"""
            for _ in range(10):
                yield b"b" * 300
        streamed = client.post("/v1/sessions/chat/files", params={"name": "s.txt"}, content=chunks(),
                               headers={"Content-Type": "text/plain"})
        assert streamed.status_code == 413
    upload_dir = temp_dir / "uploads" / "chat"
    assert not upload_dir.exists() or list(upload_dir.iterdir()) == []


def test_upload_guards_session_and_file_ids_and_filenames(temp_dir):
    """会话不存在返回 404；不安全的会话 ID、附件 ID 被拒绝；文件名去掉路径和控制字符。"""
    workspace = Workspace(_root=temp_dir)
    _session(workspace)
    with _client(workspace) as client:
        assert _upload(client, "missing", "a.txt", b"x").status_code == 404
        assert _upload(client, "..", "a.txt", b"x").status_code in (400, 404)
        assert _upload(client, "a..b\\c", "a.txt", b"x").status_code == 400
        assert client.get("/v1/sessions/chat/files/..%2F..%2Fchat.json").status_code in (400, 404)
        assert client.get("/v1/sessions/chat/files/not-an-id").status_code == 400
        ref = _upload(client, "chat", "../../etc/pass\x00wd\r\n.txt", b"secret", "text/plain").json()
    assert ref["name"] == "passwd.txt"
    assert not (temp_dir / "etc").exists()
    assert attachments.sanitize_filename("C:\\Users\\me\\" + "很长" * 100 + ".txt").endswith(".txt")
    assert len(attachments.sanitize_filename("x" * 500 + ".md")) == attachments.MAX_NAME_LENGTH
    assert attachments.sanitize_filename("  \x07 ") == "未命名文件"


def test_chat_with_attachments_saves_references_only(temp_dir):
    """带 attachment_ids 的聊天把附件引用存进用户消息，会话 JSON 里没有文件内容；旧请求不受影响。"""
    workspace = Workspace(_root=temp_dir)
    _session(workspace)
    calls = []

    def fake_run(*, session, user_input, attachments=None, **_kwargs):
        calls.append(attachments)
        message = {"role": "user", "content": user_input}
        if attachments:
            message["attachments"] = attachments
        session.add(message)
        session.add({"role": "assistant", "content": "看到了"})
        return "看到了"

    with patch("qrclaw.server.routes.run_agent", side_effect=fake_run), _client(workspace) as client:
        image = _upload(client, "chat", "图.png", PNG, "image/png").json()
        note = _upload(client, "chat", "a.txt", b"hello", "text/plain").json()
        response = client.post("/v1/chat/completions", json={"session_id": "chat", "messages": [
            {"role": "user", "content": "看看这些"}], "attachment_ids": [image["id"], note["id"]]})
        assert response.status_code == 200, response.text
        plain = client.post("/v1/chat/completions", json={"session_id": "chat", "messages": [{"role": "user", "content": "没有附件"}]})
        assert plain.status_code == 200
        detail = client.get("/v1/sessions/chat").json()

        # 校验：不存在、重复、超过数量、只有附件没有文字、编辑时更换附件、没有会话 ID。
        bad = [
            ({"attachment_ids": ["0" * 32]}, "不存在"),
            ({"attachment_ids": [note["id"], note["id"]]}, "重复"),
            ({"attachment_ids": ["../x"]}, "无效"),
            ({"attachment_ids": [note["id"]] * 9}, "最多"),
        ]
        for extra, reason in bad:
            result = client.post("/v1/chat/completions", json={"session_id": "chat", "messages": [{"role": "user", "content": "x"}], **extra})
            assert result.status_code == 400 and reason in result.json()["detail"], (extra, result.json())
        empty = client.post("/v1/chat/completions", json={"session_id": "chat", "messages": [{"role": "user", "content": " "}],
                                                          "attachment_ids": [note["id"]]})
        assert empty.status_code == 400 and "文字" in empty.json()["detail"]
        edit = client.post("/v1/chat/completions", json={"session_id": "chat", "edit_message_id": detail["messages"][-2]["uuid"],
                                                         "messages": [{"role": "user", "content": "x"}], "attachment_ids": [note["id"]]})
        assert edit.status_code == 400
        no_session = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "x"}], "attachment_ids": [note["id"]]})
        assert no_session.status_code == 400

    assert calls == [[image, note], None]
    user_messages = [m for m in detail["messages"] if m["role"] == "user"]
    assert user_messages[0]["content"] == "看看这些"
    assert user_messages[0]["attachments"] == [image, note]
    assert "attachments" not in user_messages[1]
    raw = (workspace.sessions_dir / "chat.json").read_text(encoding="utf-8")
    assert base64.b64encode(PNG).decode()[:40] not in raw
    assert "hello" not in raw


def test_cancelled_turn_and_edit_keep_attachments(temp_dir):
    """取消时补写的用户消息带附件；编辑重跑保留原消息的附件。"""
    from qrclaw.cancellation import TaskCancelledError
    workspace = Workspace(_root=temp_dir)
    _session(workspace)

    def cancelled_run(**_kwargs):
        raise TaskCancelledError()

    with _client(workspace) as client:
        ref = _upload(client, "chat", "a.txt", b"hello", "text/plain").json()
        with patch("qrclaw.server.routes.run_agent", side_effect=cancelled_run):
            client.post("/v1/chat/completions", json={"session_id": "chat", "messages": [{"role": "user", "content": "停下"}],
                                                      "attachment_ids": [ref["id"]]})
        saved = client.get("/v1/sessions/chat").json()["messages"]
        assert saved[-1]["content"] == "停下" and saved[-1]["attachments"] == [ref]

        def rerun(*, session, record_user_message, **_kwargs):
            assert record_user_message is False
            session.add({"role": "assistant", "content": "改好了"})
            return "改好了"

        with patch("qrclaw.server.routes.run_agent", side_effect=rerun):
            response = client.post("/v1/chat/completions", json={"session_id": "chat", "edit_message_id": saved[-1]["uuid"],
                                                                  "messages": [{"role": "user", "content": "重新来"}]})
        assert response.status_code == 200, response.text
        edited = client.get("/v1/sessions/chat").json()["messages"]
    assert (edited[0]["content"], edited[0]["attachments"]) == ("重新来", [ref])


def test_model_messages_use_image_url_and_inline_text(temp_dir, monkeypatch):
    """发给模型的消息：图片是 image_url data URL，文本内联并截断，丢失的附件用文字占位，且不带 attachments 键。"""
    workspace = Workspace(_root=temp_dir)
    session = _session(workspace)
    monkeypatch.setattr(attachments, "TEXT_INLINE_MAX_CHARS", 10)
    image = attachments.save_attachment(workspace, "chat", "图.png", "image/png", [PNG])
    long_text = attachments.save_attachment(workspace, "chat", "长.txt", "text/plain", ["一二三四五六七八九十十一十二".encode()])
    gone = attachments.save_attachment(workspace, "chat", "旧.md", "text/plain", [b"old"])
    attachments.delete_attachment_files(workspace, "chat", [gone["id"]])
    session.add({"role": "user", "content": "请看", "attachments": [image, long_text, gone]})
    init_context_manager(session, workspace, is_sub_agent=True)
    seen = []

    class FakeLLM:
        def chat(self, messages, **_kwargs):
            seen.append(json.loads(json.dumps(messages)))
            return LLMResponse(content="好的")

    with patch("qrclaw.graph.nodes.react_loop.get_llm_service", return_value=FakeLLM()):
        assert ReactLoopNode().run(session, Console(file=StringIO()), workspace, True, is_sub_agent=True) == "好的"

    user = next(m for m in seen[0] if m["role"] == "user")
    assert "attachments" not in user
    parts = user["content"]
    assert parts[0] == {"type": "text", "text": "请看"}
    assert parts[1] == {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{base64.b64encode(PNG).decode()}"}}
    assert parts[2]["type"] == "text" and parts[2]["text"].startswith("【附件 长.txt】")
    assert "一二三四五六七八九十" in parts[2]["text"] and "十一十二" not in parts[2]["text"]
    assert "已截断" in parts[2]["text"] and "共 14 个字符" in parts[2]["text"]
    assert parts[3] == {"type": "text", "text": "[附件 旧.md 已删除]"}
    # 会话里仍是字符串 content + 引用，不含 base64。
    restored = Session(workspace.sessions_dir, "chat")
    assert restored.messages[0]["content"] == "请看"
    assert "base64" not in (workspace.sessions_dir / "chat.json").read_text(encoding="utf-8")
    # 路由判断只拿到文字标注。
    routed = build_router_messages(restored.messages, "判断")[1]
    assert routed["content"] == "请看\n[附件: 图.png, 长.txt, 旧.md]" and "attachments" not in routed


def test_token_estimate_ignores_base64_and_uses_constants(temp_dir):
    """上下文估算：图片按固定常量，文本按大小折算；模型消息里的 data URL 也不按 base64 长度计算。"""
    big_image = {"id": "a" * 32, "name": "大图.png", "mime": "image/png", "size": 9_000_000, "kind": "image"}
    plain = {"role": "user", "content": "看图"}
    with_image = {**plain, "attachments": [big_image]}
    base = count_messages_tokens([plain])
    assert count_messages_tokens([with_image]) - base == attachments.IMAGE_TOKEN_ESTIMATE
    text_ref = {"id": "b" * 32, "name": "a.txt", "mime": "text/plain", "size": 3000, "kind": "text"}
    assert count_messages_tokens([{**plain, "attachments": [text_ref]}]) - base == attachments.estimate_tokens([text_ref])
    data_url = "data:image/png;base64," + "A" * 500_000
    model_message = {"role": "user", "content": [{"type": "text", "text": "看图"}, {"type": "image_url", "image_url": {"url": data_url}}]}
    assert count_messages_tokens([model_message]) < base + attachments.IMAGE_TOKEN_ESTIMATE + 50
    tools = [{"type": "function", "function": {"name": "noop", "description": "", "parameters": {"type": "object", "properties": {}}}}]
    assert count_messages_tokens([model_message], tools=tools) < 3000

    workspace = Workspace(_root=temp_dir)
    session = _session(workspace)
    session.add(with_image)
    assert session.prompt_tokens < 2000


def test_compression_prompt_mentions_attachments_without_content(temp_dir, monkeypatch):
    """压缩摘要只写 [附件: 文件名]，不把图片 base64 或文件全文交给摘要模型。"""
    workspace = Workspace(_root=temp_dir)
    session = _session(workspace)
    image = attachments.save_attachment(workspace, "chat", "截图.png", "image/png", [PNG])
    doc = attachments.save_attachment(workspace, "chat", "需求.txt", "text/plain", ["机密全文".encode()])
    session.add({"role": "user", "content": "旧问题", "attachments": [image, doc]})
    session.add({"role": "assistant", "content": "旧回答"})
    session.add({"role": "user", "content": "新问题"})
    monkeypatch.setattr(compressor, "_pick_recent", lambda messages, max_tokens=None: (messages[-1:], messages[:-1]))
    prompts = []

    class FakeLLM:
        def chat(self, messages, **_kwargs):
            prompts.append(messages[0]["content"])
            return LLMResponse(content="摘要")

    with patch("qrclaw.llm_service.get_llm_service", return_value=FakeLLM()):
        assert compressor.summarize(session) is True
    assert "[user]: 旧问题 [附件: 截图.png, 需求.txt]" in prompts[0]
    assert "机密全文" not in prompts[0] and "base64" not in prompts[0]


def test_deleting_session_or_last_message_removes_files(temp_dir):
    """删除最后一条用户消息清掉它的附件；删除会话清掉整个附件目录；未发送的附件可单独移除。"""
    workspace = Workspace(_root=temp_dir)
    session = _session(workspace)
    first = attachments.save_attachment(workspace, "chat", "一.txt", "text/plain", [b"1"])
    second = attachments.save_attachment(workspace, "chat", "二.png", "image/png", [PNG])
    pending = attachments.save_attachment(workspace, "chat", "未发送.txt", "text/plain", [b"3"])
    session.add({"role": "user", "content": "第一轮", "attachments": [first]})
    session.add({"role": "assistant", "content": "回复一"})
    session.add({"role": "user", "content": "第二轮", "attachments": [second]})
    last_id = session.messages[-1]["uuid"]
    folder = temp_dir / "uploads" / "chat"
    with _client(workspace) as client:
        assert client.delete(f"/v1/sessions/chat/files/{first['id']}").status_code == 409
        assert client.delete(f"/v1/sessions/chat/files/{pending['id']}").json() == {"deleted": True}
        assert client.delete(f"/v1/sessions/chat/files/{pending['id']}").status_code == 404
        assert client.delete(f"/v1/sessions/chat/messages/{last_id}").status_code == 200
        assert (folder / f"{first['id']}.bin").exists()
        assert not (folder / f"{second['id']}.bin").exists() and not (folder / f"{second['id']}.json").exists()
        assert client.delete("/v1/sessions/chat").status_code == 200
    assert not folder.exists()
    # 没有附件的会话删除时什么都不做，不安全的 ID 直接忽略。
    attachments.delete_session_attachments(workspace, "never-uploaded")
    attachments.delete_session_attachments(workspace, "../outside")


def test_model_failure_with_images_shows_reason_and_hint(temp_dir):
    """模型拒绝图片时主循环返回「错误：…」；对话含图片时按失败处理，原因和提示都能显示出来。"""
    workspace = Workspace(_root=temp_dir)
    _session(workspace)

    def failing_run(*, session, user_input, attachments=None, **_kwargs):
        session.add({"role": "user", "content": user_input, "attachments": attachments})
        return "错误：LiteLLM 流式调用失败: image input is not supported"

    with patch("qrclaw.server.routes.run_agent", side_effect=failing_run), _client(workspace) as client:
        image = _upload(client, "chat", "图.png", PNG, "image/png").json()
        response = client.post("/v1/chat/completions", json={"session_id": "chat", "stream": True, "attachment_ids": [image["id"]],
                                                             "messages": [{"role": "user", "content": "看图"}]})
        detail = client.get("/v1/sessions/chat").json()
    assert "image input is not supported" in response.text and "可能不支持图片" in response.text
    assert "image input is not supported" in detail["run_error"] and "可能不支持图片" in detail["run_error"]
