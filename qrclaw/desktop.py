"""桌面应用托管的本地服务，沿用 QRClaw 的工作空间、配置与 WebUI。"""

import asyncio
import errno
import http.client
import json
import multiprocessing
import os
import socket
import stat
import sys
import threading
from typing import TextIO

import uvicorn

HOST = "127.0.0.1"
PORT = 19746


def bind_listener() -> socket.socket:
    """优先保留 WebUI 的固定来源，端口被占用时由系统分配备用端口。"""
    try:
        return socket.create_server((HOST, PORT))
    except OSError as error:
        if error.errno != errno.EADDRINUSE:
            raise
        return socket.create_server((HOST, 0))


def watch_parent(server: uvicorn.Server) -> None:
    """仅由宿主的管道控制退出，避免子进程或控制台输入组件读到该管道。"""
    if sys.stdin is None or not stat.S_ISFIFO(os.fstat(0).st_mode):
        return
    pipe = os.dup(0)
    with open(os.devnull, "rb") as empty:
        os.dup2(empty.fileno(), 0)

    def wait_for_eof() -> None:
        """宿主关闭管道或意外退出时通知 Uvicorn 执行应用退出流程。"""
        try:
            while os.read(pipe, 4096):
                pass
        finally:
            os.close(pipe)
            server.should_exit = True

    threading.Thread(target=wait_for_eof, daemon=True, name="桌面宿主监听").start()


def check_health(port: int) -> None:
    """直连已绑定的回环地址，验证工作空间分发和实际 API 都已可用。"""
    client = http.client.HTTPConnection(HOST, port, timeout=5)
    try:
        client.request("GET", "/health")
        response = client.getresponse()
        if response.status != 200 or json.load(response) != {"status": "ok", "service": "qrclaw-local-api"}:
            raise RuntimeError("桌面服务健康检查失败")
    finally:
        client.close()


class DesktopServer(uvicorn.Server):
    """在应用完成启动并确认健康后，向桌面宿主报告一次实际地址。"""

    def __init__(self, config: uvicorn.Config, output: TextIO):
        """保存宿主独占的就绪通道。"""
        super().__init__(config)
        self.output = output
        self.startup_error: Exception | None = None

    async def startup(self, sockets=None) -> None:
        """沿用 Uvicorn 的生命周期，健康检查失败时也正常关闭后台服务。"""
        await super().startup(sockets)
        if not self.started or self.should_exit:
            return
        try:
            await asyncio.to_thread(check_health, self.config.port)
            if not self.should_exit:
                print(f"QRCLAW_READY http://{HOST}:{self.config.port}", file=self.output, flush=True)
        except Exception as error:
            self.startup_error = error
            self.should_exit = True


def run(output: TextIO) -> None:
    """直接传入已监听的套接字，避免选完端口再绑定的竞争。"""
    from qrclaw.server.app import app

    with bind_listener() as listener:
        config = uvicorn.Config(
            app, host=HOST, port=listener.getsockname()[1],
            access_log=False, proxy_headers=False, log_config=None,
            lifespan="on", timeout_graceful_shutdown=3,
        )
        server = DesktopServer(config, output)
        watch_parent(server)
        server.run(sockets=[listener])
        if server.startup_error is not None:
            raise server.startup_error
        if not server.started:
            raise RuntimeError("桌面服务未能启动")


def main() -> int:
    """保留协议输出，避免第三方库及其子进程向宿主输出请求内容或配置。"""
    multiprocessing.freeze_support()
    # 使用内置的模型元数据，避免离线启动时等待第三方网络请求。
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    os.environ.setdefault("LITELLM_LOCAL_BLOG_POSTS", "True")
    os.environ.setdefault("LITELLM_LOCAL_ANTHROPIC_BETA_HEADERS", "True")
    with (
        os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n") as output,
        os.fdopen(os.dup(2), "w", encoding="utf-8") as diagnostics,
    ):
        with open(os.devnull, "w") as quiet:
            os.dup2(quiet.fileno(), 1)
            os.dup2(quiet.fileno(), 2)
        try:
            run(output)
            return 0
        except Exception as error:
            print(f"桌面引擎启动失败（{type(error).__name__}）", file=diagnostics, flush=True)
            return 1


if __name__ == "__main__":
    sys.exit(main())
