from __future__ import annotations

import time
import uuid
import json
from queue import Empty, Full, Queue
from threading import Event, Thread
from threading import BoundedSemaphore, RLock
from io import StringIO
from typing import Any

from fastapi import APIRouter, Body, HTTPException
from fastapi.responses import StreamingResponse
from rich.console import Console

from qrclaw import attachments
from qrclaw.agent import get_memory_integration, run as run_agent
from qrclaw.cancellation import (
    CancelToken,
    TaskCancelledError,
    bind_cancel_token,
    cancel_session_run,
    register_session_token,
    unregister_session_token,
)
from qrclaw.config import MAX_CONCURRENT_RUNS
from qrclaw.memory.context.session.events import STREAMED_STATUS_CODES, SessionEvent, status_code, status_event
from qrclaw.subagent_progress import cancel_sub_agents_for_parent, has_active_sub_agents, sub_agent_snapshot
from qrclaw.tools.spawn_agent import cancel_tasks_for_session
from qrclaw.workspace import Workspace
from qrclaw.logger import get_logger

from .errors import http_errors
from .schemas import (
    MODEL_ID,
    ChatCompletionRequest,
    ChatMessage,
    CreateSessionRequest,
    RenameSessionRequest,
    SessionDetail,
    SessionSummary,
)
from .session_service import SessionService, reload_session, session_file
from .session_titles import schedule_title
from .wiki_routes import build_wiki_router
from .trace_routes import build_trace_router
from .upload_routes import build_upload_router
from .session_search_routes import build_session_search_router
from .scheduler_routes import build_scheduler_router

logger = get_logger("qrclaw.server.routes")
# 同时执行的对话数上限，超出的请求显示「等待执行」。每次运行的会话、工作空间、上下文和记忆节点都按线程隔离，
# 同一会话不会并发（见 chat_completions 里的 runs 检查），上限只用来避免同时向模型发出过多请求。
_run_slots = BoundedSemaphore(MAX_CONCURRENT_RUNS)
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
SESSION_MISSING = {FileNotFoundError: (404, "会话不存在")}
IMAGE_HINT = "对话中包含图片，当前模型可能不支持图片输入；可以换用支持图片的模型，或新建对话后重试"


def _sse(data: Any, *, event: str | None = None, event_id: int | None = None) -> str:
    """组装一帧 SSE 文本，正文按 JSON 输出且保留中文。"""
    head = (f"id: {event_id}\n" if event_id is not None else "") + (f"event: {event}\n" if event else "")
    return f"{head}data: {json.dumps(data, ensure_ascii=False)}\n\n"


def _latest_user_message(messages: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((message for message in reversed(messages) if message.get("role") == "user"), None)


def _latest_user_uuid(messages: list[dict[str, Any]]) -> str | None:
    latest = _latest_user_message(messages)
    return latest.get("uuid") if latest is not None else None


def _user_message(content: str, refs: list[dict[str, Any]]) -> dict[str, Any]:
    """会话里的用户消息：content 保持字符串，附件只存引用。"""
    return {"role": "user", "content": content, **({"attachments": refs} if refs else {})}


def _with_image_hint(message: str, messages: list[dict[str, Any]]) -> str:
    """对话里有图片时，在失败原因后补一句可能的原因；没有图片时原样返回。"""
    if IMAGE_HINT in message or not attachments.has_images(messages):
        return message
    return f"{message}（{IMAGE_HINT}）"


def build_router(workspace: Workspace) -> APIRouter:
    router = APIRouter()
    service = SessionService(workspace)
    router.include_router(build_wiki_router(workspace))
    # 各功能的接口写在各自的文件里；这些路由先于下面的 /v1/sessions/{session_id} 注册。
    router.include_router(build_trace_router(workspace))
    router.include_router(build_upload_router(workspace))
    router.include_router(build_session_search_router(workspace))
    router.include_router(build_scheduler_router(workspace))
    runs: dict[str, str] = {}
    failures: dict[str, str] = {}
    run_done_events: dict[str, Event] = {}
    status_lock = RLock()

    def run_status(session_id: str) -> str:
        """调用方持 status_lock；主任务结束但子任务仍在输出时也算运行中。"""
        running_child = sub_agent_snapshot(session_id, workspace.sessions_dir) is not None
        return runs.get(session_id, "running" if running_child else "idle")

    def is_busy(session_id: str) -> bool:
        """主任务排队或运行中，或仍有子任务。"""
        return (session_id in runs or sub_agent_snapshot(session_id, workspace.sessions_dir) is not None
                or has_active_sub_agents(session_id, workspace.sessions_dir))

    def with_status(detail: dict[str, Any]) -> dict[str, Any]:
        with status_lock:
            return {**detail, "run_status": run_status(detail["id"]),
                    "active_subagents": has_active_sub_agents(detail["id"], workspace.sessions_dir),
                    "run_error": failures.get(detail["id"])}

    def ensure_session_idle(session_id: str) -> None:
        """修改会话历史前确认主任务和子任务都已结束。"""
        if is_busy(session_id):
            raise HTTPException(status_code=409, detail="会话仍在执行任务，暂时不能修改")

    def saved_session(session_id: str):
        """读取已保存的会话，不存在时返回 404。"""
        with http_errors(SESSION_MISSING):
            return service.get_saved_session(session_id)

    @router.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "qrclaw-local-api"}

    @router.get("/v1/models")
    def models() -> dict[str, Any]:
        return {
            "object": "list",
            "data": [
                {
                    "id": MODEL_ID,
                    "object": "model",
                    "created": int(time.time()),
                    "owned_by": "qrclaw",
                }
            ],
        }

    @router.get("/v1/sessions", response_model=list[SessionSummary])
    def list_session_api() -> list[dict[str, Any]]:
        return [with_status(summary) for summary in service.list_sessions()]

    @router.post("/v1/sessions", response_model=SessionDetail)
    def create_session_api(request: CreateSessionRequest | None = Body(default=None)) -> dict[str, Any]:
        with status_lock:
            if request and request.session_id in runs:
                raise HTTPException(status_code=409, detail="会话仍在执行任务")
            session = service.create_session(request.session_id if request else None)
        return with_status(service.describe_session(session))

    @router.get("/v1/sessions/{session_id}", response_model=SessionDetail)
    def get_session_api(session_id: str, messages_from: int = 0, events_from: int = 0,
                        history_version: int | None = None) -> dict[str, Any]:
        """读取会话；带上已有的历史版本和长度时只返回新增部分，避免运行中反复下载整份会话。"""
        # 避免返回旧内容和刚完成的 idle 状态，让页面误以为结果已完整。
        with status_lock:
            session = saved_session(session_id)
            return with_status(service.describe_session(session, messages_from=messages_from, events_from=events_from,
                                                        history_version=history_version))

    @router.patch("/v1/sessions/{session_id}", response_model=SessionDetail)
    def rename_session_api(session_id: str, request: RenameSessionRequest) -> dict[str, Any]:
        """修改会话标题，不影响消息和执行过程。"""
        title = request.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="会话标题不能为空")
        with status_lock:
            session = service.get_session(session_id)
            with http_errors(SESSION_MISSING):
                session.set_title(title)
            return with_status(service.describe_session(session))

    @router.delete("/v1/sessions/{session_id}/messages/{message_id}", response_model=SessionDetail)
    def delete_latest_user_message_api(session_id: str, message_id: str) -> dict[str, Any]:
        """删除最后一轮用户消息及对应回复、过程事件和子会话。"""
        with status_lock:
            ensure_session_idle(session_id)
            session = service.get_session(session_id)
            latest = _latest_user_message(session.messages)
            removed_files = attachments.referenced_ids([latest]) if latest is not None and latest.get("uuid") == message_id else set()
            with http_errors({**SESSION_MISSING, ValueError: 409}):
                service.rewrite_latest_user_turn(session, message_id, None)
            # 删掉的消息带的附件文件一并清理；仍被更早消息引用的保留。
            attachments.delete_attachment_files(workspace, session_id, removed_files - attachments.referenced_ids(session.messages))
            failures.pop(session_id, None)
            return with_status(service.describe_session(session))

    @router.get("/v1/sessions/{session_id}/events/stream")
    def stream_session_events(session_id: str, after: int = -1) -> StreamingResponse:
        """按会话事件序号推送过程状态，断线后可从 after 继续。"""
        if after < -1:
            raise HTTPException(status_code=400, detail="after 必须大于或等于 -1")
        saved_session(session_id)

        def events():
            """从已保存事件续发状态，任务结束且事件排空后关闭。"""
            cursor = after
            live_revision = -1
            while True:
                with status_lock:
                    session = service.get_session(session_id)
                    saved = list(session.events)
                    child = sub_agent_snapshot(session_id, workspace.sessions_dir)
                    running = session_id in runs or child is not None or has_active_sub_agents(session_id, workspace.sessions_dir)
                for index in range(cursor + 1, len(saved)):
                    cursor = index
                    event = saved[index]
                    is_step = status_code(event) in STREAMED_STATUS_CODES
                    if is_step or event.get("kind") in ("tool_status", "subagent", "message_saved", "context_usage", "compression"):
                        visible = {key: event[key] for key in ("kind", "title", "content", "created_at", "meta") if key in event}
                        yield _sse(visible, event="progress", event_id=index)
                if child is not None and child["revision"] != live_revision:
                    live_revision = child["revision"]
                    yield _sse({"text": child["text"]}, event="live_text")
                if not running:
                    break
                time.sleep(0.2)

        return StreamingResponse(events(), media_type="text/event-stream", headers=SSE_HEADERS)

    @router.post("/v1/sessions/{session_id}/cancel")
    def cancel_session_api(session_id: str) -> dict[str, Any]:
        """停止指定会话正在排队或运行的任务及关联子任务。"""
        with status_lock:
            saved_session(session_id)
            done_event = run_done_events.get(session_id)
            is_active = is_busy(session_id)

        if not is_active:
            return {"cancelled": False, "session_id": session_id, "run_status": "idle"}

        cancel_session_run(workspace.sessions_dir, session_id)
        cancel_tasks_for_session(workspace.sessions_dir, session_id, join_timeout=0.5)
        if done_event is not None:
            done_event.wait(timeout=2.0)
        cancel_sub_agents_for_parent(workspace.sessions_dir, session_id)

        with status_lock:
            final_status = run_status(session_id)
            failures.pop(session_id, None)
        return {"cancelled": True, "session_id": session_id, "run_status": final_status}

    @router.delete("/v1/sessions/{session_id}")
    def delete_session_api(session_id: str) -> dict[str, Any]:
        with status_lock:
            ensure_session_idle(session_id)
            deleted = service.delete_session(session_id)
            failures.pop(session_id, None)
        if not deleted:
            raise HTTPException(status_code=404, detail="session not found")
        return {"deleted": True}

    @router.post("/v1/chat/completions")
    def chat_completions(request: ChatCompletionRequest):
        """执行一次 Agent 对话；流式请求持续发送标准聊天片段。"""
        user_input = _latest_user_text(request.messages)
        if not user_input:
            raise HTTPException(status_code=400, detail="请输入文字说明后再发送附件" if request.attachment_ids
                                else "messages 中缺少 user 内容")
        if request.edit_message_id is not None and not request.session_id:
            raise HTTPException(status_code=400, detail="编辑消息需要指定会话 ID")
        attachment_refs: list[dict[str, Any]] = []
        if request.attachment_ids:
            if not request.session_id:
                raise HTTPException(status_code=400, detail="发送附件需要指定会话 ID")
            if request.edit_message_id is not None:
                raise HTTPException(status_code=400, detail="编辑消息时不能更换附件，原消息的附件会保留")
            with http_errors({attachments.AttachmentError: 400}):
                attachment_refs = attachments.resolve_attachments(workspace, request.session_id, request.attachment_ids)

        with status_lock:
            if request.session_id in runs:
                raise HTTPException(status_code=409, detail="会话已有任务正在执行，请等待完成")
            if request.edit_message_id is not None:
                ensure_session_idle(request.session_id)
            session = service.get_session(request.session_id) if request.session_id else service.create_session()
            if request.edit_message_id is not None:
                if not session_file(session).exists():
                    raise HTTPException(status_code=404, detail="会话不存在")
                latest_user = _latest_user_message(session.messages)
                if latest_user is None or latest_user.get("uuid") != request.edit_message_id:
                    raise HTTPException(status_code=409, detail="只能编辑最后一条用户消息，请刷新会话")
            memory_integration = get_memory_integration(workspace, session)
            # 请求排队期间也有新活动，不能把等待执行误判成会话闲置。
            memory_integration.on_run_start()
            initial_user_uuid = _latest_user_uuid(session.messages)
            token: CancelToken = register_session_token(workspace.sessions_dir, session.session_id)
            done_event = Event()
            run_done_events[session.session_id] = done_event
            runs[session.session_id] = "queued"
            failures.pop(session.session_id, None)
        console = Console(file=StringIO(), highlight=False)

        def _finalize_cancelled_session(rewritten: bool, streamed_text: str) -> None:
            """取消任务时补齐未入库的当轮用户消息、部分流式正文，并写入 run_cancelled 事件。"""
            reload_session(session)
            if not session_file(session).exists():
                return
            if request.edit_message_id is not None:
                if not rewritten:
                    try:
                        service.rewrite_latest_user_turn(session, request.edit_message_id, user_input)
                    except Exception as exc:
                        logger.warning("取消编辑请求时重写末轮消息失败：%s", exc)
            elif _latest_user_uuid(session.messages) == initial_user_uuid:
                session.add(_user_message(user_input, attachment_refs))

            reload_session(session)
            if streamed_text:
                user_idx = next(
                    (i for i in range(len(session.messages) - 1, -1, -1) if session.messages[i].get("role") == "user"),
                    -1,
                )
                turn_assistants = [
                    m.get("content", "")
                    for m in session.messages[user_idx + 1:]
                    if m.get("role") == "assistant"
                    and m.get("kind") != "execution_report"
                    and isinstance(m.get("content"), str)
                ] if user_idx >= 0 else []
                already_saved = "".join(turn_assistants)
                unsaved = (
                    streamed_text[len(already_saved):]
                    if streamed_text.startswith(already_saved)
                    else (streamed_text if not already_saved else "")
                )
                if unsaved.strip():
                    session.add({"role": "assistant", "content": unsaved})
                    session.add_event(SessionEvent(kind="message_saved", title="消息已保存"))

            session.add_event(status_event("run_cancelled", "任务已由用户停止"))

        def execute(on_delta=None):
            """统一维护非流式和流式运行状态，支持排队与执行期随时取消。"""
            streamed_chunks: list[str] = []
            rewritten = False
            slot_acquired = False

            def tracked_delta(delta: str) -> None:
                streamed_chunks.append(delta)
                if on_delta is not None:
                    on_delta(delta)

            try:
                with bind_cancel_token(token):
                    while not _run_slots.acquire(timeout=0.05):
                        token.check()
                    slot_acquired = True
                    try:
                        token.check()
                        with status_lock:
                            runs[session.session_id] = "running"
                        if request.edit_message_id is not None:
                            service.rewrite_latest_user_turn(session, request.edit_message_id, user_input)
                            rewritten = True
                        token.check()
                        kwargs = dict(
                            user_input=user_input,
                            session=session,
                            console=console,
                            workspace=workspace,
                            auto_confirm=True,
                            plan_enabled=request.plan_enabled,
                        )
                        if request.edit_message_id is not None:
                            kwargs["record_user_message"] = False
                        if attachment_refs:
                            kwargs["attachments"] = attachment_refs
                        if on_delta is not None:
                            kwargs["on_delta"] = tracked_delta
                        result = run_agent(**kwargs)
                        token.check()
                        # 模型调用失败时主循环返回「错误：…」而不抛异常；对话里有图片时按失败处理，让页面显示原因。
                        if (isinstance(result, str) and result.startswith("错误：") and "LiteLLM" in result
                                and attachments.has_images(session.messages)):
                            raise RuntimeError(_with_image_hint(result.removeprefix("错误："), session.messages))
                    finally:
                        if slot_acquired:
                            _run_slots.release()
                if not session.title:
                    schedule_title(workspace.sessions_dir, session.session_id)
                return result
            except TaskCancelledError:
                _finalize_cancelled_session(rewritten, "".join(streamed_chunks))
                with status_lock:
                    failures.pop(session.session_id, None)
                raise
            except Exception as exc:
                if token.is_cancelled():
                    _finalize_cancelled_session(rewritten, "".join(streamed_chunks))
                    with status_lock:
                        failures.pop(session.session_id, None)
                    raise TaskCancelledError() from exc
                message = _with_image_hint(str(exc), session.messages)
                with status_lock:
                    failures[session.session_id] = message
                if message != str(exc):
                    raise RuntimeError(message) from exc
                raise
            finally:
                if token.is_cancelled():
                    cancel_tasks_for_session(workspace.sessions_dir, session.session_id, join_timeout=0.3)
                    cancel_sub_agents_for_parent(workspace.sessions_dir, session.session_id)
                if memory_integration._busy:
                    try:
                        memory_integration.on_react_loop_end(session)
                    except Exception as exc:
                        # Agent 初始化或替代运行器异常时也解除闲置暂停。
                        logger.warning("会话记忆提取收尾失败：%s", exc, exc_info=True)
                unregister_session_token(workspace.sessions_dir, session.session_id, token)
                with status_lock:
                    runs.pop(session.session_id, None)
                    if run_done_events.get(session.session_id) is done_event:
                        run_done_events.pop(session.session_id, None)
                    done_event.set()

        if request.stream:
            chunks: Queue[tuple[str, str]] = Queue(maxsize=256)
            connected = Event()
            connected.set()
            created = int(time.time())
            completion_id = f"chatcmpl-{uuid.uuid4().hex}"

            def enqueue(kind: str, value: str) -> None:
                """有界排队；页面离开时停止送片段，Agent 继续执行。"""
                while connected.is_set():
                    try:
                        chunks.put((kind, value), timeout=0.2)
                        return
                    except Full:
                        continue

            def publish(delta: str) -> None:
                enqueue("delta", delta)

            def worker() -> None:
                """客户端离开后仍让 Agent 完成并保存会话；用户主动停止时发送正常结束帧。"""
                try:
                    execute(publish)
                    enqueue("done", "")
                except TaskCancelledError:
                    enqueue("done", "")
                except Exception as exc:
                    enqueue("error", str(exc))

            Thread(target=worker, name=f"chat-{session.session_id}", daemon=True).start()

            def frame(delta: dict[str, Any], finish_reason=None) -> str:
                """生成外部客户端可解析的聊天完成片段。"""
                payload = {"id": completion_id, "object": "chat.completion.chunk", "created": created,
                           "model": request.model or MODEL_ID,
                           "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}]}
                return _sse(payload)

            def stream():
                """从后台队列读取正文，结束或断开时停止排队片段。"""
                try:
                    yield frame({"role": "assistant", "content": ""})
                    while True:
                        try:
                            kind, value = chunks.get(timeout=0.5)
                        except Empty:
                            yield ": ping\n\n"
                            continue
                        if kind == "delta":
                            yield frame({"content": value})
                        elif kind == "done":
                            yield frame({}, "stop")
                            yield "data: [DONE]\n\n"
                            break
                        else:
                            yield _sse({"error": {"message": value}})
                            yield "data: [DONE]\n\n"
                            break
                finally:
                    connected.clear()

            return StreamingResponse(stream(), media_type="text/event-stream",
                                     headers={**SSE_HEADERS, "X-QRClaw-Session-ID": session.session_id})

        try:
            content = execute()
        except TaskCancelledError:
            content = ""
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        return {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": request.model or MODEL_ID,
            "session_id": session.session_id,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content or ""},
                    "finish_reason": "stop",
                }
            ],
            "usage": {**session.run_usage},
        }

    return router


def _latest_user_text(messages: list[ChatMessage]) -> str:
    for message in reversed(messages):
        if message.role != "user":
            continue
        content = message.content
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            return "\n".join(str(item.get("text") or "") for item in content
                             if isinstance(item, dict) and (item.get("type") == "text" or "text" in item)).strip()
    return ""
