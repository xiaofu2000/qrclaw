"""
wait_agents 工具

等待所有后台子 agent 完成，收集并返回结果。
使用 thread.join() 阻塞等待，不轮询，零 CPU 浪费。
"""
from pydantic import BaseModel, Field
from qrclaw.cancellation import check_cancelled
from qrclaw.tools.registry import register
from qrclaw.logger import get_logger

logger = get_logger("qrclaw.tools.wait_agents")


class WaitAgentsArgs(BaseModel):
    agent_ids: list[str] = Field(
        default_factory=list,
        description="要等待的子 agent ID 列表，不填则等待所有正在运行的子 agent"
    )


@register(
    description="等待后台子 agent 完成并收集结果。不填 agent_ids 则等待全部。",
    args_model=WaitAgentsArgs,
)
def wait_agents(agent_ids: list[str] = None) -> str:
    """
    阻塞等待子 agent 完成，使用 thread.join() 零 CPU 等待。

    Args:
        agent_ids: 要等待的子 agent ID 列表，空则等待全部
    Returns:
        str: 所有子 agent 的执行结果汇总
    """
    check_cancelled()
    from qrclaw.tools.spawn_agent import get_task_pool, get_task_pool_lock
    from qrclaw.run_context import get_session, get_workspace
    from qrclaw.workspace import Workspace

    task_pool = get_task_pool()
    lock = get_task_pool_lock()
    session = get_session()
    parent_id = session.session_id if session else ""
    workspace_id = str((get_workspace() or Workspace("default")).sessions_dir.resolve())

    with lock:
        own_tasks = {agent_id: task for (root, owner, agent_id), task in task_pool.items()
                     if root == workspace_id and owner == parent_id}
        if not own_tasks:
            return "没有正在运行的子 agent"

        # 确定要等待的 agent
        if agent_ids:
            targets = {aid: own_tasks[aid] for aid in agent_ids if aid in own_tasks}
            not_found = [aid for aid in agent_ids if aid not in own_tasks]
            if not_found:
                logger.warning(f"未找到子 agent: {not_found}")
        else:
            targets = dict(own_tasks)

        # 只等 running 状态的
        to_wait = {aid: t for aid, t in targets.items() if t["status"] == "running"}
        already_done = {aid: t for aid, t in targets.items() if t["status"] != "running"}

    logger.info(f"等待子 agent 完成: {list(to_wait.keys())}")

    # 短间隔等待并检查父会话取消信号
    for agent_id, task in to_wait.items():
        logger.info(f"等待子 agent: {agent_id}")
        while task["thread"].is_alive():
            check_cancelled()
            task["thread"].join(timeout=0.05)
        check_cancelled()
        logger.info(f"子 agent {agent_id} 已完成")

    # 汇总所有结果
    lines = ["## 子 agent 执行结果汇总", ""]

    with lock:
        all_targets = {**already_done, **{aid: task_pool[(workspace_id, parent_id, aid)] for aid in to_wait if (workspace_id, parent_id, aid) in task_pool}}

    for agent_id, task in all_targets.items():
        status_label = "✅ 完成" if task["status"] == "done" else "⏹ 已停止" if task["status"] == "cancelled" else "❌ 出错"
        lines.append(f"### [{status_label}] {agent_id}")
        lines.append("")
        lines.append(task["result"] or "无结果")
        lines.append("")

    # 清空已完成的任务
    with lock:
        for agent_id in all_targets:
            key = (workspace_id, parent_id, agent_id)
            if task_pool.get(key, {}).get("status") != "running":
                task_pool.pop(key, None)

    logger.info("所有子 agent 结果已收集，任务池已清理")
    return "\n".join(lines)
