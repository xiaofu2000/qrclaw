"""用同一套子进程测试检查源码入口和 QRCLAW_TEST_ENGINE 指定的独立引擎。"""

import json
import os
import queue
import re
import socket
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

from qrclaw.desktop import HOST, PORT, bind_listener


@contextmanager
def engine(home: Path):
    """从空目录启动引擎，限定就绪等待时间，退出时验证 EOF 和协议输出。"""
    binary = os.getenv("QRCLAW_TEST_ENGINE")
    command = [str(Path(binary).resolve())] if binary else [sys.executable, "-m", "qrclaw.desktop"]
    env = {"QRCLAW_HOME": str(home), "HOME": str(home), "PATH": ""}
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    if not binary:
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])

    with subprocess.Popen(
        command, cwd=home, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as process:
        try:
            ready = queue.Queue()
            threading.Thread(target=lambda: ready.put(process.stdout.readline()), daemon=True).start()
            line = ready.get(timeout=60)
            if not line:
                raise AssertionError(process.stderr.read().decode("utf-8", errors="replace"))
            assert re.fullmatch(rb"QRCLAW_READY http://127\.0\.0\.1:\d+\n", line)
            url = line.decode().split()[1]
            with httpx.Client(base_url=url, trust_env=False, timeout=20) as client:
                assert client.get("/health").json() == {"status": "ok", "service": "qrclaw-local-api"}
                yield client
            output, errors = process.communicate(timeout=10)
            assert process.returncode == 0, errors
            assert output == b""
            assert errors == b""
        finally:
            if process.poll() is None:
                process.kill()


class LocalModel(BaseHTTPRequestHandler):
    """只在回环地址模拟模型端点，让请求经过真实 Agent、LiteLLM 和会话存储。"""

    def do_POST(self):
        """返回一个不调用工具的普通回复，避免测试使用付费模型。"""
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        message = {"role": "assistant", "content": "本地回复"}
        payload = {"id": "chatcmpl-test", "created": 1, "model": request["model"]}
        if request.get("stream"):
            payload["object"] = "chat.completion.chunk"
            payload["choices"] = [{"index": 0, "finish_reason": "stop", "delta": message}]
            response = f"data: {json.dumps(payload)}\n\ndata: [DONE]\n\n".encode()
            content_type = "text/event-stream"
        else:
            payload["object"] = "chat.completion"
            payload["choices"] = [{"index": 0, "finish_reason": "stop", "message": message}]
            response = json.dumps(payload).encode()
            content_type = "application/json"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *args):
        """关闭测试服务器的访问日志。"""


def test_desktop_webui_and_chat(tmp_path):
    """验证静态资源、配置读取、聊天和会话回读，随后通过管道正常退出。"""
    with ThreadingHTTPServer((HOST, 0), LocalModel) as model:
        threading.Thread(target=model.serve_forever, daemon=True).start()
        try:
            (tmp_path / "config.yaml").write_text(
                f"llm:\n  model: openai/gpt-4o\n  api_key: desktop-test-only\n  base_url: http://{HOST}:{model.server_port}/v1\n",
                encoding="utf-8",
            )
            with engine(tmp_path) as client:
                html = client.get("/").raise_for_status().text
                assets = re.findall(r'(?:href|src)="(/static/[^"]+)"', html)
                assert assets and all(client.get(asset).is_success for asset in assets)
                # 桌面分包由浏览器按需加载，只验首页不足以发现安装包缺少 JS 或 CSS。
                entry = next(asset for asset in assets if asset.endswith(".js"))
                script = client.get(entry).raise_for_status().text
                chunks = set(re.findall(r"assets/DesktopApp-[\w-]+\.(?:js|css)", script))
                assert {Path(chunk).suffix for chunk in chunks} == {".js", ".css"}
                assert all(client.get("/static/" + chunk).is_success for chunk in chunks)
                assert client.get("/v1/system/config").json()["llm"]["model"] == "openai/gpt-4o"
                response = client.post("/v1/chat/completions", json={
                    "messages": [{"role": "user", "content": "你好"}],
                }).raise_for_status().json()
                assert response["choices"][0]["message"]["content"] == "本地回复"
                stream = client.post("/v1/chat/completions", json={
                    "messages": [{"role": "user", "content": "继续"}],
                    "session_id": response["session_id"],
                    "stream": True,
                }).raise_for_status()
                assert "本地回复" in stream.text and "data: [DONE]" in stream.text
                session = client.get("/v1/sessions/" + response["session_id"]).raise_for_status().json()
                assert sum(message.get("content") == "本地回复" for message in session["messages"]) == 2
        finally:
            model.shutdown()


def test_bind_listener(monkeypatch):
    """用临时端口检查有冲突时回退、冲突解除后恢复首选端口。"""
    with socket.create_server((HOST, 0)) as listener:
        address = listener.getsockname()
        monkeypatch.setattr("qrclaw.desktop.PORT", address[1])
        with bind_listener() as fallback:
            assert fallback.getsockname()[0] == HOST
            assert fallback.getsockname() != address
    with bind_listener() as preferred:
        assert preferred.getsockname() == address


def test_desktop_port_conflict(tmp_path):
    """占用首选端口时仍启动自己的实例，不能复用已有服务。"""
    try:
        occupied = socket.create_server((HOST, PORT))
    except OSError:
        occupied = None  # 其他程序已占用，不向其发请求。
    try:
        with engine(tmp_path) as client:
            assert client.base_url.port != PORT
            assert client.get("/v1/sessions").json() == []
    finally:
        if occupied is not None:
            occupied.close()
