"""
agent.py —— agent 入口

只负责：
- run()：对外接口，委托给 GraphRunner
- run_sub_agent()：启动子 agent
- 主会话记忆提取任务的对外入口（服务端通过这里访问，不直接碰图节点内部）

当前线程的会话、工作空间等运行上下文在 qrclaw.run_context；
MCP 常驻连接的生命周期在 qrclaw.mcp_integration.runtime。
"""
from typing import Callable
from rich.console import Console
from qrclaw.cancellation import (
    TaskCancelledError,
    bind_cancel_token,
    check_cancelled,
    get_cancel_token,
    register_sub_agent_token,
    unregister_sub_agent_token,
)
from qrclaw.memory.context.session import Session, status_event
from qrclaw.mcp_integration.runtime import init_mcp
from qrclaw.run_context import (
    get_agent_depth,
    get_session,
    get_workspace,
    is_sub_agent,
    register_extractor,
    set_agent_depth,
    set_session,
    set_workspace,
)
from qrclaw.workspace import Workspace
from qrclaw.logger import get_logger

logger = get_logger("qrclaw.agent")


from qrclaw.graph.runner import GraphRunner
_runner = GraphRunner()


# ── 主会话记忆提取任务（供服务端调用） ────────────────────────────────

def get_memory_integration(workspace: Workspace, session: Session):
    """取得（必要时创建）该会话的记忆提取集成对象。"""
    return _runner.react_loop._get_memory_integration(workspace, session)


def resume_memory_extractions(workspace: Workspace) -> None:
    """服务启动时恢复已有主会话的待处理正文和闲置计时。"""
    _runner.react_loop.resume_memory_extractions(workspace)


def stop_memory_extractions(workspace: Workspace, session_id: str | None = None) -> None:
    """关闭服务或删除会话时取消闲置任务；不传 session_id 时停止该工作空间全部会话。"""
    _runner.react_loop.stop_memory_extractions(workspace, session_id)


def run(
    user_input: str,
    session: Session,
    console: Console,
    workspace: Workspace,
    auto_confirm: bool = False,
    on_delta: Callable[[str], None] | None = None,
    record_user_message: bool = True,
    plan_enabled: bool | None = None,
    attachments: list[dict] | None = None,
):
    """运行主 Agent；流式回调只转发对用户可见的正文。attachments 是本条用户消息的附件引用（不含文件内容）。"""
    logger.info(f"收到用户输入: {user_input[:100]}...")

    set_session(session)
    set_workspace(workspace)
    session.start_run_usage()
    from qrclaw.tools.wiki_tools import reset_wiki_reads
    if not is_sub_agent():
        reset_wiki_reads()
    memory_integration = None
    if not is_sub_agent():
        memory_integration = get_memory_integration(workspace, session)
        register_extractor(memory_integration.extractor)
    try:
        if memory_integration:
            memory_integration.on_run_start()
        if record_user_message:
            message = {"role": "user", "content": user_input}
            if attachments:
                message["attachments"] = [dict(ref) for ref in attachments]
            session.add(message)
        if memory_integration:
            memory_integration.extractor.collect(session.messages)

        check_cancelled()

        from qrclaw.memory.context.runtime.manager import init_context_manager
        init_context_manager(session, workspace, is_sub_agent=is_sub_agent())
        if not is_sub_agent():
            # Web 服务启动时已在后台连接，这里等它连完；CLI 在首次运行时建立连接。之后各轮复用，不在本轮结束时断开。
            init_mcp()
        return _runner.run(
            user_input=user_input,
            session=session,
            console=console,
            workspace=workspace,
            auto_confirm=auto_confirm,
            is_sub_agent=is_sub_agent(),
            run_sub_agent_fn=run_sub_agent,
            on_delta=on_delta,
            plan_enabled=plan_enabled,
        )
    finally:
        if memory_integration:
            try:
                memory_integration.on_react_loop_end(session)
            except Exception as exc:
                logger.warning("记忆提取任务保存失败：%s", exc, exc_info=True)


def run_sub_agent(
    task: str,
    workspace: Workspace,
    agent_id: str,
    console: Console | None = None,
    sandbox_policy_agent_id: str | None = None,
    child_session_id: str | None = None,
    parent_session_id: str | None = None,
) -> tuple[str, Session]:
    """
    启动子 agent，返回 (结果字符串, 子session)。
    子 agent 的任务与前置步骤上下文通过 task 字符串传递。
    """
    from io import StringIO
    from rich.console import Console as RichConsole
    import uuid
    from qrclaw.sandbox import SandboxConfig, create_sandbox, destroy_sandbox, get_sandbox_config, is_sandbox_enabled, sandbox_manager
    from qrclaw.subagent_progress import append_sub_agent_text, end_sub_agent, record_sub_agent_end

    run_id = child_session_id.rsplit("-", 1)[-1] if child_session_id else uuid.uuid4().hex[:12]
    runtime_id = f"{agent_id}-{run_id}"
    policy_id = sandbox_policy_agent_id or agent_id
    sub_workspace = Workspace(agent_id=runtime_id, _root=workspace.root, _sandbox_policy_agent_id=policy_id)
    saved_session = get_session()
    saved_workspace = get_workspace()

    logger.info(f"启动子 agent: {agent_id}, 任务: {task[:100]}...")

    current_depth = get_agent_depth()
    set_agent_depth(current_depth + 1)
    logger.info(f"子 agent 深度: {current_depth + 1}")

    # 保存当前线程的 ContextManager，子 agent 执行完后恢复
    from qrclaw.memory.context.runtime.manager import get_context_manager, _thread_local as _ctx_thread_local
    try:
        saved_ctx = get_context_manager()
    except RuntimeError:
        saved_ctx = None

    state = "failed"
    sub_token, owner_token = register_sub_agent_token(
        workspace.sessions_dir,
        parent_session_id or "",
        get_cancel_token(),
    )
    try:
        with bind_cancel_token(sub_token):
            check_cancelled()
            if is_sandbox_enabled(policy_id):
                create_sandbox(agent_id=runtime_id, workspace=workspace.root, config=get_sandbox_config(policy_id) or SandboxConfig(enabled=True))
            sub_console = console or RichConsole(file=StringIO(), highlight=False)
            session_id = child_session_id or f"sub-{agent_id}-{run_id}"
            sub_session = Session(
                sessions_dir=sub_workspace.sessions_dir,
                session_id=session_id,
                resume=False,
            )
            result = run(
                task, sub_session, sub_console, sub_workspace, auto_confirm=True,
                on_delta=(lambda delta: append_sub_agent_text(session_id, delta)) if child_session_id else None,
            )
            result = result or "子 agent 未返回结果"
            if result.startswith("错误："):
                raise RuntimeError(result)
            state = "completed"
            logger.info(f"子 agent {agent_id} 执行完毕，结果长度: {len(result)} 字符")
    except TaskCancelledError as exc:
        state = "interrupted"
        if child_session_id:
            try:
                child_file = Session(workspace.sessions_dir, child_session_id)
                if child_file._path.exists():
                    child_file.add_event(status_event("run_cancelled", str(exc)))
            except Exception as save_exc:
                logger.warning("子 Agent 取消事件保存失败: %s", save_exc)
        raise
    except Exception as exc:
        if child_session_id:
            try:
                child_file = Session(workspace.sessions_dir, child_session_id)
                if child_file._path.exists():
                    child_file.add_event(status_event("run_failed", str(exc)))
            except Exception as save_exc:
                logger.warning("子 Agent 失败事件保存失败: %s", save_exc)
        raise
    finally:
        unregister_sub_agent_token(workspace.sessions_dir, parent_session_id or "", sub_token, owner_token)
        if sandbox_manager.has_sandbox(runtime_id):
            try:
                if not destroy_sandbox(runtime_id):
                    logger.warning("子 agent 沙箱清理失败: %s", runtime_id)
            except Exception as exc:
                logger.warning("子 agent 沙箱清理失败: %s: %s", runtime_id, exc)
        set_agent_depth(current_depth)
        set_session(saved_session)
        set_workspace(saved_workspace)
        _ctx_thread_local.ctx = saved_ctx
        if child_session_id:
            try:
                if parent_session_id:
                    from qrclaw.subagent_progress import sub_agent_snapshot
                    if sub_agent_snapshot(child_session_id, workspace.sessions_dir) is not None:
                        record_sub_agent_end(workspace.sessions_dir, parent_session_id, child_session_id, state)
            finally:
                end_sub_agent(child_session_id)

    return result, sub_session
