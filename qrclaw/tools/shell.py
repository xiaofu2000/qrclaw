"""
Shell 命令执行工具

支持两种模式：
1. 直接执行：在主机上直接执行命令（无沙箱）
2. 沙箱执行：在 Docker 容器中执行命令（隔离环境）
"""
import os
import subprocess
import time
from contextlib import nullcontext
from pathlib import Path
from pydantic import BaseModel, Field
from qrclaw.cancellation import TaskCancelledError, check_cancelled, get_cancel_token, terminate_process_tree
from qrclaw.tools.registry import register
from qrclaw.logger import get_logger

logger = get_logger("qrclaw.tools.shell")


class RunShellArgs(BaseModel):
    command: str = Field(description="要执行的 shell 命令，例如 ls -la 或 python3 hello.py")


def _agent_ids() -> tuple[str, str]:
    """当前 (Agent ID, 沙箱策略 Agent ID)，从 workspace 取，保证和沙箱配置一致；没有工作空间时都是 default。"""
    from qrclaw.run_context import get_workspace
    ws = get_workspace()
    return (ws.agent_id, ws.sandbox_policy_agent_id) if ws else ("default", "default")


def _get_workspace_root() -> str | None:
    """获取工作空间路径"""
    from qrclaw.run_context import get_workspace
    ws = get_workspace()
    return str(ws.root) if ws else None


def _is_sandbox_enabled() -> bool:
    """检查是否启用沙箱"""
    from qrclaw.sandbox import is_sandbox_enabled
    return is_sandbox_enabled(_agent_ids()[1])


def _exec_in_sandbox(command: str, cwd: str, timeout: int = 1800) -> str:
    """在沙箱中执行命令"""
    from qrclaw.sandbox import sandbox_manager, ContainerError, SandboxConfig, get_sandbox_config

    agent_id, policy_agent_id = _agent_ids()
    config = get_sandbox_config(policy_agent_id) or SandboxConfig(enabled=True)
    workspace = Path(cwd).resolve() if cwd else None

    try:
        # 多个会话同时执行时由 ensure_sandbox 保证只建一个容器，不会互相销毁。
        sandbox_manager.ensure_sandbox(agent_id, workspace, config)
    except Exception as e:
        logger.error(f"创建沙箱失败: {e}")
        return f"错误：沙箱创建失败，命令未执行: {e}"

    # 在沙箱中执行
    try:
        result = sandbox_manager.exec(
            agent_id=agent_id,
            command=command,
            cwd="/workspace",
            timeout=timeout,
            require_sandbox=True,
        )

        output = result.stdout
        if result.stderr:
            output += f"\n[stderr] {result.stderr}"

        if result.exit_code == 0:
            logger.info(f"沙箱命令执行成功: {command[:100]}")
        else:
            logger.warning(f"沙箱命令执行失败 (exit code {result.exit_code}): {command[:100]}")

        return output or "(无输出)"

    except ContainerError as e:
        logger.error(f"沙箱执行失败: {e}")
        return f"错误：沙箱执行失败，命令未在宿主机重试: {e}"


def _exec_direct(command: str, cwd: str, timeout: int = 1800) -> str:
    """直接在主机执行命令，支持通过 CancelToken 立即终止进程组。"""
    check_cancelled()
    token = get_cancel_token()
    proc: subprocess.Popen | None = None
    try:
        proc = subprocess.Popen(
            command,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            start_new_session=(os.name != "nt"),
        )
        deadline = time.monotonic() + timeout
        tracker = token.track_process(proc) if token is not None else nullcontext(proc)
        with tracker:
            while True:
                check_cancelled()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    terminate_process_tree(proc)
                    try:
                        proc.communicate(timeout=0.2)
                    except Exception:
                        pass
                    error_msg = "错误：命令执行超时（30分钟）"
                    logger.warning(f"命令超时: {command[:100]}")
                    return error_msg
                try:
                    stdout_bytes, stderr_bytes = proc.communicate(timeout=min(0.2, remaining))
                    break
                except subprocess.TimeoutExpired:
                    check_cancelled()
                    continue

        check_cancelled()

        encoding = "gbk" if os.name == "nt" else "utf-8"
        stdout = (stdout_bytes or b"").decode(encoding, errors="replace").strip()
        stderr = (stderr_bytes or b"").decode(encoding, errors="replace").strip()

        output = stdout
        if stderr:
            output += f"\n[stderr] {stderr}"

        if proc.returncode == 0:
            logger.info(f"命令执行成功: {command[:100]}")
        else:
            logger.warning(f"命令执行失败 (exit code {proc.returncode}): {command[:100]}")

        return output or "(无输出)"

    except TaskCancelledError:
        if proc is not None and proc.poll() is None:
            terminate_process_tree(proc)
            try:
                proc.communicate(timeout=0.2)
            except Exception:
                pass
        raise
    except subprocess.TimeoutExpired:
        if proc is not None and proc.poll() is None:
            terminate_process_tree(proc)
        error_msg = "错误：命令执行超时（30分钟）"
        logger.warning(f"命令超时: {command[:100]}")
        return error_msg
    except Exception as e:
        if proc is not None and proc.poll() is None:
            terminate_process_tree(proc)
        error_msg = f"错误：{e}"
        logger.error(f"命令执行失败: {command[:100]}, 错误: {e}", exc_info=True)
        return error_msg


@register(description="在本地执行 shell 命令，返回输出结果，超时 30 分钟", args_model=RunShellArgs, confirm=True)
def run_shell(command: str) -> str:
    """执行 shell 命令，自动检测是否启用沙箱"""
    logger.debug(f"执行 shell 命令: {command[:100]}")

    cwd = _get_workspace_root()

    if cwd:
        logger.debug(f"Shell 命令将在目录下执行: {cwd}")

    if _is_sandbox_enabled():
        logger.info(f"在沙箱中执行命令: {command[:100]}")
        return _exec_in_sandbox(command, cwd)
    else:
        logger.debug(f"直接执行命令: {command[:100]}")
        return _exec_direct(command, cwd)
