"""Web 服务模式的定时任务：每个工作空间一个调度器，负责心跳和每天定时整理记忆（做梦）。

调度器是一个后台线程，每隔 ``TICK_SECONDS`` 秒醒来一次（``tick``），每次都读取当前配置：
    心跳        heartbeat.enabled 为真时，距上次执行满 heartbeat.interval 秒就用子 Agent 跑一次 HEARTBEAT.md
    定时整理    memory.dream_schedule_enabled 为真时，时间走过 memory.dream_schedule_time（本地 HH:MM）就发起一次做梦；
                距上次发起整理超过 48 小时（DREAM_OVERDUE）时不等设定时刻，直接发起一次

「现在该不该跑 / 下次什么时候跑」都是可注入时间的纯函数（文件下半部分），方便测试。
执行记录落在 ``<工作空间>/logs/schedule.json``（不能放进 sessions/，那里的 *.json 都会被当成会话）。

定时整理按最保守的规则：
    - 只在设定时间到达那一刻触发；服务当时没开着（或电脑在休眠）就不补跑
    - 同一天只触发一次，日期落盘，重启后不会重跑
    - 没有候选会话、已有整理在运行、上次的结果还没处理（没切换也没放弃）时跳过，并记下原因
    - 从不自动切换，结果留给用户在「记忆库 → 整理记忆」里检查

超时兜底（设定时刻电脑总在休眠时，定时整理会一直错过）：
    - 每隔 OVERDUE_CHECK_INTERVAL 检查一次；距上次发起整理（不论谁发起、结果如何）超过 DREAM_OVERDUE，或从没整理过，就现在发起
    - 同样受上面的保守规则约束；不该发起时什么都不记，等下次检查
    - 服务启动、刚打开开关后先等满一个检查间隔，不会一启动就开始整理
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import threading
from typing import Any, Callable

from qrclaw.cancellation import CancelToken, bind_cancel_token
from qrclaw.heartbeat import ensure_heartbeat_file, heartbeat_tasks, run_heartbeat
from qrclaw.logger import get_logger
from qrclaw.memory.fileio import atomic_write_json
from qrclaw.workspace import Workspace

logger = get_logger("qrclaw.server.scheduler")

# 调度线程多久醒来检查一次（秒）。停止时立即唤醒，不用等满。
TICK_SECONDS = 1.0
# 心跳最短间隔（秒）：配置写成 0 或负数时按这个值，避免每秒都调用模型。
MIN_HEARTBEAT_INTERVAL = 60
# 最多保留几条心跳执行记录。
HISTORY_LIMIT = 20
# 心跳结果正文最多保存多少字。
RESULT_MAX_CHARS = 1000
# 调度线程两次检查之间隔了太久（电脑休眠后醒来），超过这个时间的设定时刻不补跑。
MISSED_GRACE = timedelta(minutes=10)
# 超时兜底：距上次发起整理超过这么久（或从没整理过），不等设定时刻就发起一次。
DREAM_OVERDUE = timedelta(hours=48)
# 超时兜底多久检查一次：要读全部整理记录和会话文件，不必每秒都做；服务启动后也先等满一个间隔。
OVERDUE_CHECK_INTERVAL = timedelta(minutes=10)
STATE_FILE = "schedule.json"


# ── 纯函数：什么时候该跑 ───────────────────────────────────────────────────────

def parse_hhmm(value: str) -> tuple[int, int]:
    """把 "HH:MM" 解析成 (时, 分)；格式不对抛 ValueError。"""
    match = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", value or "")
    if not match or int(match.group(1)) > 23 or int(match.group(2)) > 59:
        raise ValueError(f"时间格式应为 HH:MM：{value!r}")
    return int(match.group(1)), int(match.group(2))


def effective_interval(interval: int) -> int:
    return max(int(interval), MIN_HEARTBEAT_INTERVAL)


def next_heartbeat_at(base: datetime, interval: int) -> datetime:
    """下次心跳时间 = 计时起点（服务启动、开启心跳或上次执行的时刻）+ 间隔。首次执行也要等满一个间隔。"""
    return base + timedelta(seconds=effective_interval(interval))


def heartbeat_due(now: datetime, base: datetime, interval: int) -> bool:
    return now >= next_heartbeat_at(base, interval)


def crossed_schedule_time(prev: datetime, now: datetime, hhmm: str) -> datetime | None:
    """时间从 prev 走到 now（左开右闭）的途中经过的最近一个设定时刻；没经过返回 None。"""
    hour, minute = parse_hhmm(hhmm)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target > now:
        target -= timedelta(days=1)
    return target if target > prev else None


def next_dream_at(now: datetime, hhmm: str, last_date: str | None) -> datetime:
    """下次定时整理的时间：今天的设定时刻还没到、且今天没触发过就是今天，否则是明天。"""
    hour, minute = parse_hhmm(hhmm)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now or last_date == now.date().isoformat():
        target += timedelta(days=1)
    return target


def dream_decision(prev: datetime, now: datetime, hhmm: str, last_date: str | None) -> tuple[datetime | None, str]:
    """这次检查要不要发起定时整理。

    Returns:
        (经过的设定时刻, 跳过原因)：没经过设定时刻返回 (None, "")；经过了但不该跑时原因非空；
        经过了且该跑时原因为空。
    """
    target = crossed_schedule_time(prev, now, hhmm)
    if target is None:
        return None, ""
    if last_date == target.date().isoformat():
        return None, ""  # 这一天已经触发过（例如当天改了时间），不重复
    if now - target > MISSED_GRACE:
        return target, "设定时间时服务没有在运行（电脑可能在休眠），今天不补跑"
    return target, ""


def last_dream_at(dreams: list[dict]) -> datetime | None:
    """最近一次发起整理的时间（不论谁发起、结果如何、有没有放弃）；从没整理过返回 None。"""
    times = []
    for dream in dreams:
        try:
            times.append(datetime.fromisoformat(dream["created_at"]))
        except (KeyError, TypeError, ValueError):
            continue
    return max(times, default=None)


def dream_overdue(now: datetime, last: datetime | None) -> bool:
    """太久没整理：从没整理过，或距上次发起已满 DREAM_OVERDUE。"""
    return last is None or now - last >= DREAM_OVERDUE


def pending_review(dreams: list[dict]) -> dict | None:
    """已完成、但用户既没切换也没放弃的那次整理。"""
    return next((d for d in dreams if d.get("status") == "completed"
                 and not d.get("applied_at") and not d.get("archived_at")), None)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") if value else None


# ── 调度器 ────────────────────────────────────────────────────────────────────

def _default_dreams(workspace: Workspace):
    from qrclaw.memory.wiki import WikiMemory
    return WikiMemory.for_workspace(workspace.memory_dir).dreams


def _current_settings():
    """每次读最新配置：配置热更新会整体替换 settings 的各配置段。"""
    from qrclaw.config import settings
    return settings


class WorkspaceScheduler:
    """一个工作空间的心跳与定时整理。clock / heartbeat_runner / dreams_provider 可注入，便于测试。"""

    def __init__(self, workspace: Workspace, *, clock: Callable[[], datetime] = datetime.now,
                 heartbeat_runner: Callable[[Workspace], dict] | None = None,
                 dreams_provider: Callable[[Workspace], Any] | None = None,
                 settings_provider: Callable[[], Any] = _current_settings,
                 tick_seconds: float = TICK_SECONDS):
        self.workspace = workspace
        self.clock = clock
        self.heartbeat_runner = heartbeat_runner or run_heartbeat
        self.dreams_provider = dreams_provider or _default_dreams
        self.settings_provider = settings_provider
        self.tick_seconds = tick_seconds
        self.state_path = workspace.logs_dir / STATE_FILE
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._heartbeat_thread: threading.Thread | None = None
        self._heartbeat_token: CancelToken | None = None
        self.started_at: datetime | None = None
        self._last_tick: datetime | None = None
        self._heartbeat_base: datetime | None = None
        self._heartbeat_enabled: bool | None = None
        self._overdue_checked_at: datetime | None = None

    # ── 启停 ──────────────────────────────────────────────────────────────────

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """启动调度线程；第一次检查在 tick_seconds 之后，心跳要等满一个间隔才第一次执行。"""
        with self._lock:
            if self.running:
                return
            try:
                ensure_heartbeat_file(self.workspace)
            except OSError as exc:
                logger.warning("创建 HEARTBEAT.md 失败 (%s): %s", self.workspace.agent_id, exc)
            now = self.clock()
            self.started_at = self._last_tick = self._heartbeat_base = self._overdue_checked_at = now
            self._heartbeat_enabled = bool(self.settings_provider().heartbeat.enabled)
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name=f"定时任务 {self.workspace.agent_id}", daemon=True)
            self._thread.start()
            logger.info("定时任务已启动: %s", self.workspace.agent_id)

    def stop(self, timeout: float = 2.0) -> None:
        """停止调度线程，并请求正在执行的心跳子 Agent 停下（不等它结束）。"""
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        token = self._heartbeat_token
        if token is not None:
            token.cancel()

    def _loop(self) -> None:
        while not self._stop.wait(self.tick_seconds):
            try:
                self.tick()
            except Exception as exc:
                logger.error("定时任务检查失败 (%s): %s", self.workspace.agent_id, exc, exc_info=True)

    # ── 每次检查 ──────────────────────────────────────────────────────────────

    def tick(self, now: datetime | None = None) -> None:
        """检查一次：到点的心跳或定时整理就执行。测试直接传入假时间调用。"""
        now = now or self.clock()
        settings = self.settings_provider()
        with self._lock:
            if self.started_at is None:
                self.started_at = self._last_tick = self._heartbeat_base = self._overdue_checked_at = now
            prev, self._last_tick = self._last_tick or now, now

            enabled = bool(settings.heartbeat.enabled)
            if enabled and not self._heartbeat_enabled:
                self._heartbeat_base = now  # 刚打开心跳：从现在起等满一个间隔，不立即补跑
            self._heartbeat_enabled = enabled
            if enabled and heartbeat_due(now, self._heartbeat_base or now, settings.heartbeat.interval):
                self._start_heartbeat(now, trigger="schedule")

            memory = settings.memory
            if memory.dream_schedule_enabled:
                state = self._read_state()
                target, reason = dream_decision(prev, now, memory.dream_schedule_time, state["dream"].get("last_date"))
                if target is not None:
                    self._trigger_dream(now, target, reason)
                elif now - (self._overdue_checked_at or now) >= OVERDUE_CHECK_INTERVAL:
                    self._overdue_checked_at = now
                    self._trigger_overdue_dream(now)
            else:
                self._overdue_checked_at = now  # 开关关着：重新打开后先等满一个检查间隔

    # ── 心跳 ──────────────────────────────────────────────────────────────────

    @property
    def heartbeat_running(self) -> bool:
        return self._heartbeat_thread is not None and self._heartbeat_thread.is_alive()

    def run_heartbeat_now(self) -> dict:
        """立即执行一次心跳（不论开关）；已有一次在执行时不重复启动。"""
        with self._lock:
            if self.heartbeat_running:
                return {"started": False, "reason": "心跳任务正在执行，请等它完成"}
            self._start_heartbeat(self.clock(), trigger="manual")
            return {"started": True, "reason": ""}

    def _start_heartbeat(self, now: datetime, *, trigger: str) -> None:
        """调用方持 _lock。计时起点改为现在：执行完后再等满一个间隔。"""
        self._heartbeat_base = now
        if self.heartbeat_running:
            return
        token = CancelToken()
        self._heartbeat_token = token
        # 子 Agent 的运行上下文是线程级的，必须放在独立线程里跑。
        self._heartbeat_thread = threading.Thread(target=self._run_heartbeat, args=(trigger, token),
                                                  name=f"心跳 {self.workspace.agent_id}", daemon=True)
        self._heartbeat_thread.start()

    def _run_heartbeat(self, trigger: str, token: CancelToken) -> None:
        started = self.clock()
        try:
            with bind_cancel_token(token):
                record = dict(self.heartbeat_runner(self.workspace))
        except Exception as exc:  # 执行函数自身出错（正常情况下 run_heartbeat 会自己捕获）
            logger.error("心跳执行失败 (%s): %s", self.workspace.agent_id, exc, exc_info=True)
            record = {"status": "failed", "tasks": [], "result": f"执行失败: {exc}", "reason": str(exc)}
        if token.is_cancelled() and record.get("status") == "failed":
            record.update(status="canceled", reason="服务停止，心跳被中断")
        record.setdefault("started_at", _iso(started))
        record.setdefault("ended_at", _iso(self.clock()))
        record["trigger"] = trigger
        record["result"] = str(record.get("result") or "")[:RESULT_MAX_CHARS]
        with self._lock:
            state = self._read_state()
            history = [record] + list(state["heartbeat"].get("history") or [])
            state["heartbeat"]["history"] = history[:HISTORY_LIMIT]
            self._write_state(state)
            if self._heartbeat_token is token:
                self._heartbeat_token = None

    # ── 定时整理 ──────────────────────────────────────────────────────────────

    def _trigger_dream(self, now: datetime, target: datetime, reason: str = "") -> dict:
        """调用方持 _lock。按保守规则发起一次定时整理，结果（或跳过原因）落盘。"""
        record: dict[str, Any] = {"date": target.date().isoformat(), "scheduled_for": _iso(target), "at": _iso(now),
                                  "status": "skipped", "dream_id": None, "reason": reason}
        if not reason:
            try:
                dreams = self.dreams_provider(self.workspace)
                waiting = pending_review(dreams.list())
                if dreams.active() is not None:
                    record["reason"] = "已有一次记忆整理正在进行"
                elif waiting is not None:
                    record["reason"] = "上次整理的结果还没处理（需要先切换或放弃），避免结果越堆越多"
                elif not any(item["selected"] for item in dreams.candidates()):
                    record["reason"] = "没有需要整理的会话（上次整理后没有新的对话）"
                else:
                    dream = dreams.start(None, trigger="schedule")
                    record.update(status="started", dream_id=dream["id"])
            except (RuntimeError, ValueError) as exc:
                record["reason"] = str(exc)
            except Exception as exc:
                logger.error("定时整理记忆失败 (%s): %s", self.workspace.agent_id, exc, exc_info=True)
                record.update(status="failed", reason=str(exc))
        logger.info("定时整理记忆 (%s): %s %s", self.workspace.agent_id, record["status"], record["reason"])
        state = self._read_state()
        state["dream"] = {"last_date": record["date"], "last": record}
        self._write_state(state)
        return record

    def _trigger_overdue_dream(self, now: datetime) -> dict | None:
        """调用方持 _lock。超时兜底：太久没整理就现在发起一次；不该发起时什么都不记，等下次检查。"""
        try:
            dreams = self.dreams_provider(self.workspace)
            history = dreams.list(include_archived=True)
            if (not dream_overdue(now, last_dream_at(history)) or dreams.active() is not None
                    or pending_review(history) is not None
                    or not any(item["selected"] for item in dreams.candidates())):
                return None
            dream = dreams.start(None, trigger="schedule")
        except (RuntimeError, ValueError) as exc:
            logger.info("超时兜底整理记忆没有发起 (%s): %s", self.workspace.agent_id, exc)
            return None
        except Exception as exc:
            logger.error("超时兜底整理记忆失败 (%s): %s", self.workspace.agent_id, exc, exc_info=True)
            return None
        hours = int(DREAM_OVERDUE.total_seconds() // 3600)
        record = {"date": now.date().isoformat(), "scheduled_for": None, "at": _iso(now), "status": "started",
                  "dream_id": dream["id"], "reason": f"超过 {hours} 小时没有整理，自动发起"}
        logger.info("超时兜底整理记忆 (%s): 已发起 %s", self.workspace.agent_id, dream["id"])
        # 不动 last_date：兜底发起不占用当天的定时名额，到点时仍按保守规则判断。
        state = self._read_state()
        state["dream"] = {"last_date": state["dream"].get("last_date"), "last": record}
        self._write_state(state)
        return record

    # ── 状态 ──────────────────────────────────────────────────────────────────

    def _read_state(self) -> dict:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        for key in ("heartbeat", "dream"):
            if not isinstance(data.get(key), dict):
                data[key] = {}
        return data

    def _write_state(self, state: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self.state_path, state)

    def status(self) -> dict:
        """给设置页看的状态：开关、间隔、上次/下次执行时间、最近结果、跳过原因。"""
        now = self.clock()
        settings = self.settings_provider()
        with self._lock:
            state = self._read_state()
            base = self._heartbeat_base
            running = self.running
            heartbeat_running = self.heartbeat_running
        history = list(state["heartbeat"].get("history") or [])
        hb = settings.heartbeat
        heartbeat_file = self.workspace.heartbeat_file
        try:
            has_tasks = bool(heartbeat_tasks(heartbeat_file.read_text(encoding="utf-8")))
        except OSError:
            has_tasks = False

        memory = settings.memory
        dream_state = state["dream"]
        last = dict(dream_state["last"]) if isinstance(dream_state.get("last"), dict) else None
        if last and last.get("dream_id"):
            try:
                last["dream_status"] = self.dreams_provider(self.workspace).get(last["dream_id"]).get("status")
            except (FileNotFoundError, ValueError, OSError):
                last["dream_status"] = None
        return {
            "now": _iso(now),
            "scheduler_running": running,
            "heartbeat": {
                "enabled": bool(hb.enabled),
                "interval": int(hb.interval),
                "effective_interval": effective_interval(hb.interval),
                "file": str(heartbeat_file),
                "file_exists": heartbeat_file.exists(),
                "has_tasks": has_tasks,
                "running": heartbeat_running,
                "last_run_at": history[0].get("started_at") if history else None,
                "next_run_at": _iso(next_heartbeat_at(base, hb.interval)) if hb.enabled and running and base else None,
                "history": history,
            },
            "dream_schedule": {
                "enabled": bool(memory.dream_schedule_enabled),
                "time": memory.dream_schedule_time,
                "next_run_at": (_iso(next_dream_at(now, memory.dream_schedule_time, dream_state.get("last_date")))
                                if memory.dream_schedule_enabled and running else None),
                "last_date": dream_state.get("last_date"),
                "last": last,
            },
        }


# ── 按工作空间登记 ─────────────────────────────────────────────────────────────

_registry: dict[str, WorkspaceScheduler] = {}
_registry_lock = threading.Lock()


def _key(workspace: Workspace) -> str:
    return str(Path(workspace.root).resolve())


def get_scheduler(workspace: Workspace) -> WorkspaceScheduler:
    """取工作空间的调度器；还没有时新建一个（未启动，只能读状态、手动执行心跳）。"""
    with _registry_lock:
        scheduler = _registry.get(_key(workspace))
        if scheduler is None:
            scheduler = _registry[_key(workspace)] = WorkspaceScheduler(workspace)
        return scheduler


def start_scheduler(workspace: Workspace) -> WorkspaceScheduler:
    """工作空间运行时就绪时调用（WorkspaceHub._recover_runtime）。"""
    scheduler = get_scheduler(workspace)
    scheduler.start()
    return scheduler


def stop_scheduler(workspace: Workspace) -> None:
    """工作空间运行时停止时调用（WorkspaceHub._stop_runtime）。"""
    with _registry_lock:
        scheduler = _registry.pop(_key(workspace), None)
    if scheduler is not None:
        scheduler.stop()


def heartbeat_running(workspace: Workspace) -> bool:
    with _registry_lock:
        scheduler = _registry.get(_key(workspace))
    return scheduler is not None and scheduler.heartbeat_running


__all__ = ["WorkspaceScheduler", "get_scheduler", "start_scheduler", "stop_scheduler", "heartbeat_running",
           "parse_hhmm", "next_heartbeat_at", "heartbeat_due", "crossed_schedule_time", "next_dream_at",
           "dream_decision", "last_dream_at", "dream_overdue", "pending_review"]
