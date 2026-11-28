"""
MCP 常驻连接的生命周期：启动、复用、状态快照、重连与关闭。

连接在进程内常驻：第一次主 agent 运行时建立，进程退出时关闭。
"""
import asyncio
import atexit
import threading

from qrclaw.logger import get_logger

logger = get_logger("qrclaw.mcp_integration.runtime")


# ── MCP 全局状态 ──────────────────────────────────────────────────────
# 连接在进程内常驻：第一次主 agent 运行时建立，进程退出时关闭。
# 每轮重连会让有状态的服务（如已打开的二进制、索引）丢失状态，也会拖慢每条消息。
_mcp_manager = None
_mcp_loop = None
_mcp_stop = None
_mcp_thread = None
_mcp_lock = threading.Lock()
_mcp_failed = False  # 启动失败后本进程不再重试，避免每条消息都等待超时
_mcp_last_error: str | None = None
_mcp_atexit_registered = False


# ── MCP 初始化/清理辅助函数 ──────────────────────────────────────────

def init_mcp() -> bool:
    """确保 MCP 已连接并注册工具；已连接时直接复用，不重复启动服务。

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

    try:
        from concurrent.futures import Future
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
        try:
            registered = ready.result(timeout=60)
        except Exception:
            loop.call_soon_threadsafe(stop.set)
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
    except Exception as e:
        _mcp_failed = True
        _mcp_last_error = str(e) or type(e).__name__
        logger.error("MCP 初始化失败，本进程不再重试（重启后重新连接）: %s", e, exc_info=True)
        return False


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


def get_mcp_status() -> dict:
    """获取当前 MCP 服务与工具目录的连接状态快照（不主动阻塞启动连接）。"""
    from qrclaw import config

    servers_cfg = list(config.MCP_SERVERS or [])
    active = bool(config.MCP_ENABLED and servers_cfg)
    configured_enabled = config.settings.mcp.enabled

    with _mcp_lock:
        alive = _mcp_thread is not None and _mcp_thread.is_alive() and _mcp_manager is not None
        if alive:
            snapshot = _mcp_manager.get_status_snapshot()
            total_tools = len(_mcp_manager.tool_names)
            connected_count = sum(1 for item in snapshot if item["status"] == "connected")
            failed_count = sum(1 for item in snapshot if item["status"] == "failed")
            if connected_count > 0:
                overall = "connected"
            elif failed_count > 0:
                overall = "failed"
            else:
                overall = "disabled"
            return {
                "enabled": active,
                "configured_enabled": configured_enabled,
                "status": overall,
                "error": None if connected_count > 0 else next((s["error"] for s in snapshot if s.get("error")), None),
                "total_servers": len(snapshot),
                "connected_servers": connected_count,
                "total_tools": total_tools,
                "servers": snapshot,
            }

        failed = _mcp_failed
        last_error = _mcp_last_error

    if not active:
        server_items = [
            {
                "label": cfg.get("label", f"server-{idx}"),
                "transport": str(cfg.get("transport", "stdio")).lower(),
                "status": "disabled",
                "error": None,
                "description": str(cfg.get("description") or "").strip(),
                "tool_count": 0,
                "tools": [],
            }
            for idx, cfg in enumerate(servers_cfg)
        ]
        return {
            "enabled": False,
            "configured_enabled": configured_enabled,
            "status": "disabled",
            "error": None,
            "total_servers": len(server_items),
            "connected_servers": 0,
            "total_tools": 0,
            "servers": server_items,
        }

    item_status = "failed" if failed else "not_connected"
    server_items = [
        {
            "label": cfg.get("label", f"server-{idx}"),
            "transport": str(cfg.get("transport", "stdio")).lower(),
            "status": "disabled" if cfg.get("enabled") is False else item_status,
            "error": last_error if failed and cfg.get("enabled") is not False else None,
            "description": str(cfg.get("description") or "").strip(),
            "tool_count": 0,
            "tools": [],
        }
        for idx, cfg in enumerate(servers_cfg)
    ]
    return {
        "enabled": True,
        "configured_enabled": configured_enabled,
        "status": item_status,
        "error": last_error if failed else None,
        "total_servers": len(server_items),
        "connected_servers": 0,
        "total_tools": 0,
        "servers": server_items,
    }


def reconnect_mcp() -> dict:
    """安全断开旧 MCP 连接，重置失败标记，并用最新配置重新连接后返回状态。"""
    from qrclaw import config
    from qrclaw.memory.context.prompt.cache import invalidate_all_prompt_caches

    cleanup_mcp()
    if config.MCP_ENABLED and config.MCP_SERVERS:
        init_mcp()
    invalidate_all_prompt_caches()
    return get_mcp_status()
