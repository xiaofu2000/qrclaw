"""
MCP 常驻连接的生命周期：启动、复用、状态快照、重连与关闭。

连接在进程内常驻：Web 服务启动时在后台建立（CLI 等其他入口在第一次主 agent 运行时建立），进程退出时关闭。
"""
import asyncio
import atexit
import threading
import time
from concurrent.futures import Future, TimeoutError as FutureTimeout

from qrclaw.logger import get_logger
from qrclaw.mcp_integration.client import server_status

logger = get_logger("qrclaw.mcp_integration.runtime")


# ── MCP 全局状态 ──────────────────────────────────────────────────────
# 连接在进程内常驻：Web 服务启动时在后台建立（CLI 等其他入口在第一次主 agent 运行时建立），进程退出时关闭。
# 每轮重连会让有状态的服务（如已打开的二进制、索引）丢失状态，也会拖慢每条消息。
_mcp_manager = None
_mcp_loop = None
_mcp_stop = None
_mcp_thread = None
_mcp_lock = threading.Lock()
_mcp_failed = False  # 启动失败后本进程不再重试，避免每条消息都等待超时
_mcp_last_error: str | None = None
_mcp_atexit_registered = False
# 正在连接时为 True。连接期间 _mcp_lock 一直被占着，查询状态看这个标记，不去等锁。
_mcp_connecting = False
# 服务退出时设置：不再等正在进行的连接，退出不用等它连完或超时。
_mcp_abort = threading.Event()
_CONNECT_TIMEOUT = 60


class _ConnectAborted(Exception):
    """服务退出，放弃正在进行的 MCP 连接。"""


# ── MCP 初始化/清理辅助函数 ──────────────────────────────────────────

def start_mcp_in_background() -> threading.Thread | None:
    """在后台线程里提前连接 MCP，不阻塞调用方；没有启用 MCP 时什么都不做。

    连接期间到来的对话在 init_mcp 里等锁，连完直接复用，不会再连一次。
    """
    from qrclaw import config
    if not config.MCP_ENABLED or not config.MCP_SERVERS:
        return None
    thread = threading.Thread(target=init_mcp, name="mcp-warmup", daemon=True)
    thread.start()
    return thread


def abort_mcp_connect() -> None:
    """服务退出时调用：正在进行的连接不再等待，cleanup_mcp 随即可以拿到锁。

    只用于进程退出。放弃的连接线程不再管理，进程结束时随之结束；重新连接仍要等当前这次连接结束，
    否则旧连接收尾时会注销新连接注册的工具。
    """
    if _mcp_connecting:
        _mcp_abort.set()


def init_mcp() -> bool:
    """确保 MCP 已连接并注册工具；已连接时直接复用，不重复启动服务。

    后台提前连接还没结束时，这里会等它结束再返回结果。

    Returns:
        True 表示当前有可用的常驻 MCP 连接。
    """
    from qrclaw import config
    if not config.MCP_ENABLED or not config.MCP_SERVERS:
        return False
    with _mcp_lock:
        if _mcp_thread is not None and _mcp_thread.is_alive():
            return True
        if _mcp_failed:
            return False
        return _start_mcp(config.MCP_SERVERS)


def _start_mcp(servers: list) -> bool:
    """在后台线程的事件循环里连接全部服务，连接保持到 cleanup_mcp。调用方持有 _mcp_lock。"""
    global _mcp_manager, _mcp_loop, _mcp_stop, _mcp_thread, _mcp_failed, _mcp_last_error, _mcp_atexit_registered
    global _mcp_connecting

    _mcp_connecting = True
    _mcp_abort.clear()
    try:
        from qrclaw.mcp_integration import MCPManager, register_mcp_tools
        from qrclaw.mcp_integration.bridge import unregister_mcp_tools

        manager = MCPManager()
        loop = asyncio.new_event_loop()
        stop = asyncio.Event()
        ready = Future()

        async def lifecycle():
            try:
                await manager.connect_all(servers)
                registered = await register_mcp_tools(manager)
                ready.set_result(registered)
                await stop.wait()
            except BaseException as exc:
                if not ready.done():
                    ready.set_exception(exc)
                else:
                    logger.error("MCP 运行失败: %s", exc, exc_info=True)
            finally:
                await unregister_mcp_tools()
                await manager.disconnect_all()

        def worker():
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(lifecycle())
            finally:
                loop.close()

        thread = threading.Thread(target=worker, name="mcp-runtime", daemon=True)
        thread.start()
        deadline = time.monotonic() + _CONNECT_TIMEOUT
        try:
            while True:
                try:
                    registered = ready.result(timeout=0.2)
                    break
                except FutureTimeout:
                    if ready.done():
                        # 轮询超时后连接可能刚好完成。取实际结果，连接自身的异常也会原样抛出。
                        registered = ready.result()
                        break
                    if _mcp_abort.is_set():
                        raise _ConnectAborted("服务退出，放弃正在进行的 MCP 连接") from None
                    if time.monotonic() >= deadline:
                        raise
        except Exception as exc:
            try:
                loop.call_soon_threadsafe(stop.set)
            except RuntimeError:
                pass  # 连接失败后事件循环可能已经关闭，后台线程已结束。
            # 退出时不等连接线程收尾，它是守护线程，随进程结束。
            if not isinstance(exc, _ConnectAborted):
                thread.join(timeout=30)
            raise

        _mcp_manager, _mcp_loop, _mcp_stop, _mcp_thread = manager, loop, stop, thread
        _mcp_last_error = None
        if not _mcp_atexit_registered:
            # 解释器退出时守护线程会被直接终止，先关闭连接，stdio 子进程才不会遗留。
            atexit.register(cleanup_mcp)
            _mcp_atexit_registered = True
        logger.info("MCP 初始化完成，连接常驻，已注册 %d 个工具: %s", len(registered), registered)
        return True
    except _ConnectAborted as e:
        _mcp_failed = True
        _mcp_last_error = str(e)
        logger.info("%s", e)
        return False
    except Exception as e:
        _mcp_failed = True
        _mcp_last_error = str(e) or type(e).__name__
        logger.error("MCP 初始化失败，本进程不再重试（重启后重新连接）: %s", e, exc_info=True)
        return False
    finally:
        _mcp_connecting = False


def cleanup_mcp():
    """关闭常驻 MCP 连接并注销工具；服务退出或进程结束时调用，之后可重新初始化。"""
    global _mcp_manager, _mcp_loop, _mcp_stop, _mcp_thread, _mcp_failed, _mcp_last_error

    with _mcp_lock:
        _mcp_failed = False
        _mcp_last_error = None
        if _mcp_thread is None:
            return
        try:
            _mcp_loop.call_soon_threadsafe(_mcp_stop.set)
            _mcp_thread.join(timeout=30)
            if _mcp_thread.is_alive():
                logger.warning("MCP 清理超时，后台线程仍在运行")
                return
            logger.info("MCP 连接已关闭，工具已注销")
        except Exception as e:
            logger.warning("MCP 清理时出错: %s", e)
        finally:
            if not _mcp_thread.is_alive():
                _mcp_manager = _mcp_loop = _mcp_stop = _mcp_thread = None


def _status(enabled: bool, configured_enabled, status: str, error, servers: list, *,
            connected: int = 0, total_tools: int = 0) -> dict:
    return {
        "enabled": enabled,
        "configured_enabled": configured_enabled,
        "status": status,
        "error": error,
        "total_servers": len(servers),
        "connected_servers": connected,
        "total_tools": total_tools,
        "servers": servers,
    }


def get_mcp_status() -> dict:
    """获取当前 MCP 服务与工具目录的连接状态快照（不主动阻塞启动连接）。"""
    from qrclaw import config

    servers_cfg = list(config.MCP_SERVERS or [])
    active = bool(config.MCP_ENABLED and servers_cfg)
    configured_enabled = config.settings.mcp.enabled

    # 连接期间锁一直被占着（最长约 90 秒），直接报「正在连接」，设置页不跟着等。
    connecting = _mcp_connecting
    failed, last_error = False, None
    if not connecting:
        with _mcp_lock:
            alive = _mcp_thread is not None and _mcp_thread.is_alive() and _mcp_manager is not None
            if alive:
                snapshot = _mcp_manager.get_status_snapshot()
                connected_count = sum(1 for item in snapshot if item["status"] == "connected")
                if connected_count > 0:
                    overall, error = "connected", None
                else:
                    overall = "failed" if any(item["status"] == "failed" for item in snapshot) else "disabled"
                    error = next((s["error"] for s in snapshot if s.get("error")), None)
                return _status(active, configured_enabled, overall, error, snapshot,
                               connected=connected_count, total_tools=len(_mcp_manager.tool_names))

            failed = _mcp_failed
            last_error = _mcp_last_error

    # 未连接：按配置列出各服务。未启用时全部为 disabled；正在连接为 connecting，
    # 启用但尚未连上时为 not_connected，启动失败为 failed。
    item_status = "connecting" if connecting else "failed" if failed else "not_connected"
    server_items = []
    for idx, cfg in enumerate(servers_cfg):
        disabled = not active or cfg.get("enabled") is False
        server_items.append(server_status(
            cfg.get("label", f"server-{idx}"),
            str(cfg.get("transport", "stdio")).lower(),
            "disabled" if disabled else item_status,
            error=last_error if failed and not disabled else None,
            description=str(cfg.get("description") or "").strip(),
        ))
    if not active:
        return _status(False, configured_enabled, "disabled", None, server_items)
    return _status(True, configured_enabled, item_status, last_error if failed else None, server_items)


def reconnect_mcp() -> dict:
    """安全断开旧 MCP 连接，重置失败标记，并用最新配置重新连接后返回状态。"""
    from qrclaw import config
    from qrclaw.memory.context.prompt.cache import invalidate_all_prompt_caches

    cleanup_mcp()
    if config.MCP_ENABLED and config.MCP_SERVERS:
        init_mcp()
    invalidate_all_prompt_caches()
    return get_mcp_status()
