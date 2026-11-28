"""运行时 /agent、/session、/skill 命令及启动流程共用的小工具。"""
from qrclaw.config import LOG_CONSOLE_LEVEL, LOG_LEVEL, LOG_MAX_DAYS, LOG_TO_CONSOLE, LOG_TO_FILE
from qrclaw.logger import setup_logger
from qrclaw.workspace import Workspace


def setup_workspace_logger(session_id: str, workspace: Workspace) -> None:
    """按配置把日志写到该工作空间的 logs 目录，日志文件以会话 ID 区分。"""
    setup_logger(
        session_id=session_id,
        log_level=LOG_LEVEL,
        log_to_file=LOG_TO_FILE,
        log_to_console=LOG_TO_CONSOLE,
        console_level=LOG_CONSOLE_LEVEL,
        log_max_days=LOG_MAX_DAYS,
        log_dir=workspace.logs_dir,
    )


def split_command(args: str) -> tuple[str, str]:
    """拆出子命令和其余参数；没有子命令时返回空串。"""
    parts = args.strip().split(maxsplit=1)
    if not parts:
        return "", ""
    return parts[0], parts[1].strip() if len(parts) > 1 else ""
