"""
/session 命令处理模块
"""
from rich.console import Console
from rich.table import Table
from qrclaw.memory.context.session import Session, list_sessions
from qrclaw.workspace import Workspace
from qrclaw.cli.commands import setup_workspace_logger, split_command


def handle(args: str, current_session: Session, console: Console, workspace: Workspace) -> Session:
    """
    处理 /session 子命令，返回（可能切换后的）Session。

    子命令：
      list              列出当前 agent 的所有会话
      new [id]          新建并切换（不传 id 则自动生成）
      switch <id>       切换到已有会话
      delete <id>       删除指定会话
    """
    subcommand, sub_args = split_command(args)

    if not subcommand:
        _print_help(console)
        return current_session

    try:
        if subcommand == "list":
            return _cmd_list(current_session, console, workspace)
        if subcommand == "new":
            return _cmd_new(sub_args, current_session, console, workspace)
        if subcommand == "switch":
            return _cmd_switch(sub_args, current_session, console, workspace)
        if subcommand == "delete":
            return _cmd_delete(sub_args, current_session, console, workspace)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        return current_session

    console.print(f"[red]未知子命令: {subcommand}[/red]")
    _print_help(console)
    return current_session


def _cmd_list(current_session: Session, console: Console, workspace: Workspace) -> Session:
    sessions = list_sessions(workspace.sessions_dir)
    if not sessions:
        console.print("[yellow]没有已保存的会话[/yellow]")
        return current_session

    table = Table(title=f"会话列表 (agent: {workspace.agent_id})")
    table.add_column("会话 ID", style="cyan")
    table.add_column("消息数", style="green", justify="right")
    table.add_column("最后更新", style="dim")
    table.add_column("", style="bold yellow")

    for s in sessions:
        marker = "← 当前" if s["id"] == current_session.session_id else ""
        table.add_row(s["id"], str(s["message_count"]), s["updated_at"], marker)

    console.print(table)
    return current_session


def _cmd_new(session_id: str, current_session: Session, console: Console, workspace: Workspace) -> Session:
    setup_workspace_logger(session_id or "tmp", workspace)
    # 关键修复：必须传入 resume=False，否则会恢复最近的会话
    new_session = Session(sessions_dir=workspace.sessions_dir, session_id=session_id or None, resume=False)
    console.print(f"[bold cyan]已新建并切换到会话: {new_session.session_id}[/bold cyan]")
    return new_session


def _cmd_switch(session_id: str, current_session: Session, console: Console, workspace: Workspace) -> Session:
    if not session_id:
        console.print("[red]用法: /session switch <会话ID>[/red]")
        return current_session

    setup_workspace_logger(session_id, workspace)
    target = Session(sessions_dir=workspace.sessions_dir, session_id=session_id)
    msg = f"已切换到会话: {session_id}"
    if target.messages:
        msg += f"（{len(target.messages)} 条历史消息）"
    console.print(f"[bold cyan]{msg}[/bold cyan]")
    return target


def _cmd_delete(session_id: str, current_session: Session, console: Console, workspace: Workspace) -> Session:
    if not session_id:
        console.print("[red]用法: /session delete <会话ID>[/red]")
        return current_session

    if session_id == current_session.session_id:
        console.print("[red]不能删除当前正在使用的会话，请先切换到其他会话[/red]")
        return current_session

    from qrclaw.server.session_service import SessionService
    if SessionService(workspace).delete_session(session_id):
        console.print(f"[dim]会话 {session_id} 已删除[/dim]")
    else:
        console.print(f"[yellow]会话 {session_id} 不存在[/yellow]")

    return current_session


def _print_help(console: Console) -> None:
    console.print("[dim]用法: /session <list|new|switch|delete> [会话ID][/dim]")
    console.print("[dim]  list              列出所有会话[/dim]")
    console.print("[dim]  new [id]          新建会话（不传 id 则自动生成）[/dim]")
    console.print("[dim]  switch <id>       切换会话[/dim]")
    console.print("[dim]  delete <id>       删除会话[/dim]")
