"""
心跳机制

按固定间隔用后台子 Agent 执行 HEARTBEAT.md 中列出的任务。
长期记忆（Wiki）由提取与整理流程自动维护，不属于心跳任务。
"""
import re
import threading
from datetime import datetime
from typing import Callable, Optional
from qrclaw.logger import get_logger

logger = get_logger("qrclaw.heartbeat")

# 默认心跳间隔（秒）
DEFAULT_INTERVAL = 3600  # 1 小时


class Heartbeat:
    """心跳管理器"""
    
    def __init__(self, interval: int = DEFAULT_INTERVAL):
        self.interval = interval
        self.running = False
        self.thread: Optional[threading.Thread] = None
        self.last_heartbeat: Optional[datetime] = None
        self.on_trigger: Optional[Callable] = None  # 触发时的回调函数
        self._stop_event = threading.Event()
        
    def start(self, on_trigger: Callable = None):
        """
        启动心跳线程。
        
        Args:
            on_trigger: 触发时的回调函数
        """
        if self.running:
            logger.warning("Heartbeat 已在运行中")
            return
            
        self.on_trigger = on_trigger
        self.running = True
        self._stop_event.clear()
        
        self.thread = threading.Thread(
            target=self._run_loop,
            name="heartbeat",
            daemon=True
        )
        self.thread.start()
        logger.info(f"Heartbeat 已启动，间隔 {self.interval} 秒")
        
    def stop(self):
        """停止心跳线程"""
        if not self.running:
            return
            
        self.running = False
        self._stop_event.set()
        
        if self.thread:
            self.thread.join(timeout=5)
            logger.info("Heartbeat 已停止")
            
    def _run_loop(self):
        """心跳主循环"""
        while self.running and not self._stop_event.wait(self.interval):
            try:
                self._do_heartbeat()
            except Exception as e:
                logger.error(f"Heartbeat 执行失败: {e}", exc_info=True)
                
    def _do_heartbeat(self):
        """执行心跳任务"""
        self.last_heartbeat = datetime.now()
        logger.info(f"Heartbeat 触发: {self.last_heartbeat}")
        
        if self.on_trigger:
            try:
                self.on_trigger()
            except Exception as e:
                logger.error(f"Heartbeat 回调执行失败: {e}", exc_info=True)


def start_heartbeat(
    interval: int = DEFAULT_INTERVAL,
    on_trigger: Callable = None
) -> Heartbeat:
    """
    创建并启动一个心跳实例（不再保存全局单例，调用方自己持有返回值）。

    命令行模式每个进程只调用一次；Web 服务模式由 ``qrclaw.server.scheduler``
    给每个工作空间各建一个调度器，不经过这里。

    Args:
        interval: 心跳间隔（秒）
        on_trigger: 触发时的回调函数

    Returns:
        Heartbeat 实例
    """
    heartbeat = Heartbeat(interval=interval)
    heartbeat.start(on_trigger=on_trigger)
    return heartbeat


def ensure_heartbeat_file(workspace) -> bool:
    """HEARTBEAT.md 不存在时写入默认模板；返回是否新建了文件。"""
    if workspace.heartbeat_file.exists():
        return False
    workspace.heartbeat_file.write_text(get_default_heartbeat_content(), encoding="utf-8")
    return True


def task_lines(tasks: str) -> list[str]:
    """从任务正文里取出每个列表条目的文字（去掉列表符号），用于在界面上列出执行了哪些任务。"""
    items = []
    for line in tasks.splitlines():
        match = re.match(r"\s*(?:[-*+]|\d+[.)])\s+(\S.*)$", line)
        if match:
            items.append(match.group(1).strip())
    return items


def heartbeat_tasks(content: str) -> str:
    """注释之外没有列表条目时视为没有任务，避免空模板触发模型调用。"""
    body = re.sub(r"<!--.*?-->", "", content, flags=re.S)
    has_task = any(re.match(r"\s*([-*+]|\d+[.)])\s+\S", line) for line in body.splitlines())
    return body.strip() if has_task else ""


def run_heartbeat(workspace, run_fn: Optional[Callable] = None) -> dict:
    """
    执行一次心跳任务并返回结构化记录，供 Web 服务落盘展示。

    Returns:
        dict: ``status`` 为 ``done`` / ``skipped`` / ``failed``；``tasks`` 是执行的任务条目；
        ``result`` 是子 Agent 的汇报（跳过时为空，失败时是 ``执行失败: 原因``）；``reason`` 是跳过原因。
    """
    record = {"started_at": datetime.now().isoformat(timespec="seconds"), "ended_at": None,
              "status": "skipped", "tasks": [], "result": "", "reason": ""}

    def finish(**changes) -> dict:
        record.update(changes, ended_at=datetime.now().isoformat(timespec="seconds"))
        return record

    heartbeat_file = workspace.heartbeat_file
    if not heartbeat_file.exists():
        logger.warning("HEARTBEAT.md 不存在，跳过心跳任务")
        return finish(reason="HEARTBEAT.md 不存在")

    tasks = heartbeat_tasks(heartbeat_file.read_text(encoding="utf-8"))
    if not tasks:
        logger.info("HEARTBEAT.md 中没有任务，跳过心跳")
        return finish(reason="HEARTBEAT.md 里没有任务条目")
    record["tasks"] = task_lines(tasks)

    if run_fn is None:
        from qrclaw.agent import run_sub_agent as run_fn

    task = f"""请执行以下心跳任务。静默执行，完成后简要汇报结果。

{tasks}

注意：
1. 不要打扰用户，静默执行
2. 完成后简要汇报：做了什么、结果如何
"""

    logger.info("心跳任务开始执行")

    try:
        # 创建心跳专用子 agent
        result, _ = run_fn(task, workspace, "heartbeat", sandbox_policy_agent_id=workspace.sandbox_policy_agent_id)
        logger.info(f"心跳任务执行完成: {result[:100]}...")
        return finish(status="done", result=result)
    except Exception as e:
        logger.error(f"心跳任务执行失败: {e}", exc_info=True)
        return finish(status="failed", result=f"执行失败: {e}", reason=str(e))


def execute_heartbeat_tasks(workspace, run_fn: Optional[Callable] = None) -> str:
    """
    执行心跳任务（后台子 agent），命令行模式使用。

    Args:
        workspace: 当前工作空间
        run_fn: 运行子 agent 的函数，签名同 ``qrclaw.agent.run_sub_agent``；
            不传时延迟导入它，基础设施层不在导入期依赖 agent 入口。
    Returns:
        str: 执行结果摘要；没有任务时返回空字符串
    """
    return run_heartbeat(workspace, run_fn)["result"]


def get_default_heartbeat_content() -> str:
    """生成默认的 HEARTBEAT.md 内容"""
    return """# Heartbeat 任务

<!--
在下方用列表写出需要定期执行的任务，每行一条，例如：
- 检查某个目录下的测试是否通过，失败时把原因追加到指定文件

没有任务条目时，心跳不会调用模型。
长期记忆（Wiki）由系统自动提取和整理，不需要在这里安排记忆维护。
-->

## 任务

"""
