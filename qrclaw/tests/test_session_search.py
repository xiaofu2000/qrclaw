"""历史会话搜索与导出接口。"""
from __future__ import annotations

import json
import os
import time
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from qrclaw.server.app import create_app
from qrclaw.server.session_search import make_snippet, message_text, search_sessions
from qrclaw.workspace import Workspace


def write(workspace, session_id, messages, title="", age=0):
    path = workspace.sessions_dir / f"{session_id}.json"
    path.write_text(json.dumps({"title": title, "messages": messages, "events": [], "history_version": 0},
                               ensure_ascii=False), encoding="utf-8")
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


@pytest.fixture
def workspace(tmp_path):
    ws = Workspace(_root=tmp_path)
    write(ws, "s-old", [{"role": "user", "content": "怎么用 Docker 部署 QRClaw？"},
                        {"role": "assistant", "content": "先写 Dockerfile，再 docker compose up。"}], title="部署讨论", age=300)
    write(ws, "s-new", [
        {"role": "user", "content": [{"type": "text", "text": "帮我看看这张截图里的报错"}, {"type": "image_url", "image_url": {"url": "data:"}}],
         "attachments": [{"id": "att1", "name": "报错截图.png", "mime": "image/png", "size": 1024, "kind": "image"}]},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "Docker 工具结果里的秘密内容 TOOLONLY"},
        {"role": "assistant", "content": "报错是因为 docker 守护进程没启动。"},
    ], age=10)
    write(ws, "sub-step-1-x", [{"role": "user", "content": "子任务里也提到 Docker"}])
    write(ws, "s-summary", [
        {"role": "assistant", "kind": "assistant", "content": "[SUMMARY] 以下是之前对话的结构化摘要：\n用户在学习 Agent 原理"},
        {"role": "user", "content": "继续讲讲心跳"},
    ], title="学习笔记", age=100)
    return ws


def test_message_text_and_snippet():
    assert message_text({"content": [{"type": "text", "text": "甲"}, {"type": "image_url"}, {"type": "text", "text": "乙"}]}) == "甲\n乙"
    assert message_text({"content": None}) == ""
    text = "前" * 100 + "关键词" + "后" * 100
    snippet = make_snippet(text, ["关键词"], radius=5)
    assert snippet == "…前前前前前关键词后后后后后…"


def test_search_is_case_insensitive_and_excludes_tools_and_sub_sessions(workspace):
    result = search_sessions(workspace.sessions_dir, "docker")
    assert [item["id"] for item in result["items"]] == ["s-new", "s-old"], "按更新时间倒序，子会话不搜"
    assert result["total"] == 2
    new = result["items"][0]
    assert new["match_count"] == 1 and new["matches"][0]["message_index"] == 3
    assert new["matches"][0]["role"] == "assistant" and "docker" in new["matches"][0]["snippet"]
    assert search_sessions(workspace.sessions_dir, "TOOLONLY")["total"] == 0, "工具结果不搜"
    assert search_sessions(workspace.sessions_dir, "   ") == {"items": [], "total": 0}


def test_search_chinese_multi_terms_and_list_content(workspace):
    # 两个词都要命中（可以分别在标题和正文里）
    both = search_sessions(workspace.sessions_dir, "部署 compose")
    assert [item["id"] for item in both["items"]] == ["s-old"]
    assert search_sessions(workspace.sessions_dir, "部署 不存在的词")["total"] == 0
    # list 形式的 content 也能搜到
    shot = search_sessions(workspace.sessions_dir, "截图")
    assert shot["items"][0]["id"] == "s-new" and shot["items"][0]["matches"][0]["role"] == "user"
    # 只命中标题
    title_only = search_sessions(workspace.sessions_dir, "学习笔记")
    assert title_only["items"][0]["id"] == "s-summary" and title_only["items"][0]["match_count"] == 0
    assert search_sessions(workspace.sessions_dir, "docker", limit=1)["total"] == 2


def test_search_and_export_api(workspace):
    with TestClient(create_app(workspace), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        body = client.get("/v1/search/sessions", params={"q": "DOCKER", "limit": 20}).json()
        assert [item["id"] for item in body["items"]] == ["s-new", "s-old"]
        assert set(body["items"][0]) == {"id", "title", "updated_at", "match_count", "matches"}
        assert client.get("/v1/search/sessions").json() == {"items": [], "total": 0}

        md = client.get("/v1/sessions/s-new/export", params={"format": "md"})
        assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
        disposition = md.headers["content-disposition"]
        assert disposition.startswith("attachment;") and 'filename="session-s-new.md"' in disposition
        assert unquote(disposition.split("filename*=UTF-8''")[1]).endswith("帮我看看这张截图里的报错-s-new.md")
        text = md.text
        assert text.startswith("# 帮我看看这张截图里的报错")
        assert "## 用户" in text and "**附件**：报错截图.png" in text
        assert "> 调用工具：read_file" in text and "TOOLONLY" not in text, "工具结果不放进 Markdown"
        assert text.index("帮我看看") < text.index("read_file") < text.index("守护进程")

        summary = client.get("/v1/sessions/s-summary/export").text
        assert "## 此前对话的压缩摘要" in summary and "[SUMMARY]" not in summary and "用户在学习 Agent 原理" in summary

        raw = client.get("/v1/sessions/s-old/export", params={"format": "json"})
        assert raw.headers["content-type"].startswith("application/json")
        assert raw.json()["title"] == "部署讨论" and len(raw.json()["messages"]) == 2
        assert "%E9%83%A8%E7%BD%B2%E8%AE%A8%E8%AE%BA-s-old.json" in raw.headers["content-disposition"]

        assert client.get("/v1/sessions/missing/export").status_code == 404
        assert client.get("/v1/sessions/sub-step-1-x/export").status_code == 404, "子 Agent 会话不导出"
        assert client.get("/v1/sessions/s-old/export", params={"format": "pdf"}).status_code == 400
        # 导出路由不影响原有的会话详情接口
        assert client.get("/v1/sessions/s-old").json()["id"] == "s-old"
