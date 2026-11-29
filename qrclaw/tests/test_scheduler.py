"""Web 服务的定时任务：心跳与定时整理记忆。用假时钟、假执行函数和假做梦对象，不真的等时间、不调真实模型。"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from qrclaw.server import scheduler as scheduler_module
from qrclaw.server.app import create_app
from qrclaw.server.scheduler import (
    WorkspaceScheduler, crossed_schedule_time, dream_decision, dream_overdue, get_scheduler, heartbeat_due,
    last_dream_at, next_dream_at, next_heartbeat_at, parse_hhmm, pending_review,
)
from qrclaw.workspace import Workspace


T0 = datetime(2026, 11, 28, 2, 0, 0)


# ── 纯函数 ────────────────────────────────────────────────────────────────────

def test_parse_hhmm_accepts_only_valid_times():
    assert parse_hhmm("03:00") == (3, 0)
    assert parse_hhmm("7:05") == (7, 5)
    for bad in ("24:00", "12:60", "3点", "", "12-30"):
        with pytest.raises(ValueError):
            parse_hhmm(bad)


def test_heartbeat_waits_a_full_interval_and_has_a_minimum():
    assert next_heartbeat_at(T0, 3600) == T0 + timedelta(hours=1)
    assert not heartbeat_due(T0 + timedelta(seconds=3599), T0, 3600)
    assert heartbeat_due(T0 + timedelta(seconds=3600), T0, 3600)
    # 间隔写成 0 也不会每秒都跑
    assert next_heartbeat_at(T0, 0) == T0 + timedelta(seconds=scheduler_module.MIN_HEARTBEAT_INTERVAL)


def test_crossed_schedule_time_and_next_dream_time():
    assert crossed_schedule_time(T0, T0 + timedelta(hours=1), "03:00") == datetime(2026, 11, 28, 3, 0)
    assert crossed_schedule_time(T0, T0 + timedelta(minutes=59), "03:00") is None
    # 跨过午夜
    late = datetime(2026, 11, 27, 23, 59, 30)
    assert crossed_schedule_time(late, late + timedelta(minutes=1), "00:00") == datetime(2026, 11, 28, 0, 0)
    # 正好在设定时刻启动的那一秒不算「走过」
    assert crossed_schedule_time(datetime(2026, 11, 28, 3, 0), datetime(2026, 11, 28, 3, 0, 1), "03:00") is None

    assert next_dream_at(T0, "03:00", None) == datetime(2026, 11, 28, 3, 0)
    assert next_dream_at(datetime(2026, 11, 28, 4, 0), "03:00", None) == datetime(2026, 11, 29, 3, 0)
    # 今天已经触发过（当天把时间改晚了）：下次是明天
    assert next_dream_at(T0, "03:00", "2026-11-28") == datetime(2026, 11, 29, 3, 0)


def test_dream_decision_skips_same_day_and_missed_times():
    target = datetime(2026, 11, 28, 3, 0)
    assert dream_decision(T0, T0 + timedelta(hours=1, seconds=1), "03:00", None) == (target, "")
    assert dream_decision(T0, T0 + timedelta(hours=1, seconds=1), "03:00", "2026-11-28") == (None, "")
    # 电脑休眠到 8 点才醒：不补跑，但记下原因
    hit, reason = dream_decision(T0, datetime(2026, 11, 28, 8, 0), "03:00", None)
    assert hit == target and "不补跑" in reason


def test_last_dream_time_and_overdue_after_48_hours():
    assert last_dream_at([]) is None
    # 不论谁发起、结果如何都算；没有时间的旧记录忽略
    dreams = [{"created_at": "2026-11-25T10:00:00", "status": "failed"}, {"created_at": "2026-11-26T02:00:00"}, {"status": "completed"}]
    assert last_dream_at(dreams) == datetime(2026, 11, 26, 2, 0)
    assert dream_overdue(T0, None), "从没整理过也算太久没整理"
    assert dream_overdue(T0, T0 - timedelta(hours=48))
    assert not dream_overdue(T0, T0 - timedelta(hours=47, minutes=59))


def test_pending_review_finds_unhandled_completed_dream():
    assert pending_review([{"status": "completed", "applied_at": "x"}, {"status": "failed"}]) is None
    assert pending_review([{"id": "a", "status": "completed", "applied_at": None}])["id"] == "a"


# ── 调度器 ────────────────────────────────────────────────────────────────────

class Clock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def make_settings(*, heartbeat=True, interval=3600, dream=False, time="03:00"):
    return SimpleNamespace(heartbeat=SimpleNamespace(enabled=heartbeat, interval=interval),
                           memory=SimpleNamespace(dream_schedule_enabled=dream, dream_schedule_time=time))


class FakeDreams:
    """只记录调用的假做梦对象；没有 apply 方法——调度器绝不能自动切换。"""

    def __init__(self, *, candidates=True, active=None, dreams=None, now=T0):
        self._candidates = [{"id": "s1", "selected": candidates}]
        self._active = active
        self._dreams = list(dreams or [])
        self.started = []
        self.now = now  # 新发起的整理记这个时间

    def list(self, include_archived=False):
        return [d for d in self._dreams if include_archived or not d.get("archived_at")]

    def active(self):
        return self._active

    def candidates(self):
        return self._candidates

    def start(self, session_ids=None, instructions="", *, trigger="manual"):
        dream = {"id": f"drm_20261128_030000_{len(self.started):06x}", "status": "pending", "trigger": trigger,
                 "created_at": self.now.isoformat()}
        self.started.append(dream)
        self._dreams.insert(0, dream)
        return dream

    def get(self, dream_id):
        return next(d for d in self.started if d["id"] == dream_id)


@pytest.fixture
def make_scheduler(tmp_path):
    created = []

    def factory(*, settings=None, dreams=None, runner=None, now=T0, root=None):
        clock = Clock(now)
        box = {"settings": settings or make_settings()}
        calls = []

        def fake_runner(workspace):
            calls.append(clock())
            return {"status": "done", "tasks": ["检查测试"], "result": "全部通过", "reason": ""}

        scheduler = WorkspaceScheduler(Workspace(_root=root or tmp_path), clock=clock, heartbeat_runner=runner or fake_runner,
                                       dreams_provider=lambda ws: dreams or FakeDreams(),
                                       settings_provider=lambda: box["settings"], tick_seconds=3600)
        scheduler.start()
        created.append(scheduler)
        return scheduler, clock, box, calls
    yield factory
    for scheduler in created:
        scheduler.stop()


def wait_heartbeat(scheduler):
    thread = scheduler._heartbeat_thread
    if thread is not None:
        thread.join(timeout=5)


def test_heartbeat_runs_after_interval_and_records_history(make_scheduler, tmp_path):
    scheduler, clock, box, calls = make_scheduler()
    assert (tmp_path / "HEARTBEAT.md").exists(), "没有 HEARTBEAT.md 时像命令行模式一样创建模板"

    clock.now = T0 + timedelta(seconds=3599)
    scheduler.tick()
    assert calls == []
    clock.now = T0 + timedelta(seconds=3600)
    scheduler.tick()
    wait_heartbeat(scheduler)
    assert len(calls) == 1

    status = scheduler.status()["heartbeat"]
    assert status["last_run_at"] and status["history"][0]["result"] == "全部通过"
    assert status["history"][0]["trigger"] == "schedule"
    assert status["next_run_at"] == (T0 + timedelta(seconds=7200)).isoformat(timespec="seconds")
    # 记录落在 logs/ 下，不在 sessions/ 里冒充会话
    assert (tmp_path / "logs" / "schedule.json").exists()
    assert not list((tmp_path / "sessions").glob("*.json"))

    # 配置热加载：间隔改短后按新值计算
    box["settings"] = make_settings(interval=600)
    clock.now = T0 + timedelta(seconds=4200)
    scheduler.tick()
    wait_heartbeat(scheduler)
    assert len(calls) == 2


def test_heartbeat_disabled_then_enabled_waits_again(make_scheduler):
    scheduler, clock, box, calls = make_scheduler(settings=make_settings(heartbeat=False))
    clock.now = T0 + timedelta(hours=5)
    scheduler.tick()
    assert calls == [] and scheduler.status()["heartbeat"]["next_run_at"] is None
    box["settings"] = make_settings(heartbeat=True)
    scheduler.tick()  # 刚打开：从现在起等满一个间隔
    assert calls == []
    clock.now += timedelta(hours=1)
    scheduler.tick()
    wait_heartbeat(scheduler)
    assert len(calls) == 1


def test_run_heartbeat_now_and_history_limit(make_scheduler):
    scheduler, clock, box, calls = make_scheduler()
    for _ in range(scheduler_module.HISTORY_LIMIT + 3):
        assert scheduler.run_heartbeat_now()["started"] is True
        wait_heartbeat(scheduler)
    history = scheduler.status()["heartbeat"]["history"]
    assert len(history) == scheduler_module.HISTORY_LIMIT and history[0]["trigger"] == "manual"


def test_failed_heartbeat_is_recorded(make_scheduler):
    def broken(workspace):
        raise RuntimeError("模型不可用")
    scheduler, *_ = make_scheduler(runner=broken)
    scheduler.run_heartbeat_now()
    wait_heartbeat(scheduler)
    record = scheduler.status()["heartbeat"]["history"][0]
    assert record["status"] == "failed" and "模型不可用" in record["result"]


def test_scheduled_dream_starts_once_per_day_and_survives_restart(make_scheduler, tmp_path):
    dreams = FakeDreams()
    scheduler, clock, box, _ = make_scheduler(settings=make_settings(dream=True), dreams=dreams)
    assert scheduler.status()["dream_schedule"]["next_run_at"] == "2026-11-28T03:00:00"
    clock.now = datetime(2026, 11, 28, 3, 0, 1)
    scheduler.tick()
    assert [d["trigger"] for d in dreams.started] == ["schedule"]
    last = scheduler.status()["dream_schedule"]["last"]
    assert last["status"] == "started" and last["dream_id"] == dreams.started[0]["id"] and last["dream_status"] == "pending"
    assert scheduler.status()["dream_schedule"]["next_run_at"] == "2026-11-29T03:00:00"

    # 当天把时间改晚：不重复触发
    box["settings"] = make_settings(dream=True, time="04:00")
    clock.now = datetime(2026, 11, 28, 4, 0, 1)
    scheduler.tick()
    assert len(dreams.started) == 1
    scheduler.stop()

    # 重启后（新调度器读同一个记录文件），当天也不会重跑
    restarted, clock2, _, _ = make_scheduler(settings=make_settings(dream=True, time="05:00"), dreams=dreams,
                                             now=datetime(2026, 11, 28, 4, 59, 59))
    clock2.now = datetime(2026, 11, 28, 5, 0, 1)
    restarted.tick()
    assert len(dreams.started) == 1


@pytest.mark.parametrize("dreams, reason", [
    (FakeDreams(candidates=False), "没有需要整理的会话"),
    (FakeDreams(active={"id": "drm_x", "status": "running"}), "正在进行"),
    (FakeDreams(dreams=[{"id": "drm_y", "status": "completed", "applied_at": None}]), "还没处理"),
])
def test_scheduled_dream_skips_with_reason(make_scheduler, dreams, reason):
    scheduler, clock, _, _ = make_scheduler(settings=make_settings(dream=True), dreams=dreams)
    clock.now = datetime(2026, 11, 28, 3, 0, 1)
    scheduler.tick()
    last = scheduler.status()["dream_schedule"]["last"]
    assert dreams.started == [] and last["status"] == "skipped" and reason in last["reason"]


def test_scheduled_dream_not_made_up_when_service_was_off(make_scheduler):
    dreams = FakeDreams()
    # 服务 3 点之后才启动：今天不补跑
    scheduler, clock, _, _ = make_scheduler(settings=make_settings(dream=True), dreams=dreams,
                                            now=datetime(2026, 11, 28, 3, 30))
    clock.now = datetime(2026, 11, 28, 3, 30, 1)
    scheduler.tick()
    assert dreams.started == [] and scheduler.status()["dream_schedule"]["last"] is None
    # 白天才打开定时整理，也不会因为 3 点已过而立刻触发
    scheduler2, clock2, box, _ = make_scheduler(settings=make_settings(dream=False), dreams=dreams,
                                                now=datetime(2026, 11, 28, 10, 0))
    box["settings"] = make_settings(dream=True)
    clock2.now = datetime(2026, 11, 28, 10, 0, 1)
    scheduler2.tick()
    assert dreams.started == []


def test_scheduled_dream_disabled_does_nothing(make_scheduler):
    dreams = FakeDreams()
    scheduler, clock, _, _ = make_scheduler(dreams=dreams)
    clock.now = datetime(2026, 11, 28, 3, 0, 1)
    scheduler.tick()
    assert dreams.started == [] and scheduler.status()["dream_schedule"]["next_run_at"] is None


def old_dream(hours_ago, **fields):
    """一次从 NOON 往前数 hours_ago 小时发起、已经切换过的整理。"""
    return {"id": "drm_old", "status": "completed", "applied_at": "x", "archived_at": None,
            "created_at": (NOON - timedelta(hours=hours_ago)).isoformat()} | fields


NOON = datetime(2026, 11, 28, 12, 0, 0)


def test_overdue_dream_starts_without_waiting_for_schedule_time(make_scheduler):
    """每天 3 点电脑都在休眠：超过 48 小时没整理，白天服务开着时就发起一次。"""
    dreams = FakeDreams(dreams=[old_dream(49)], now=NOON)
    scheduler, clock, _, _ = make_scheduler(settings=make_settings(dream=True), dreams=dreams, now=NOON)
    # 服务刚启动先等满一个检查间隔
    clock.now = NOON + timedelta(minutes=9)
    scheduler.tick()
    assert dreams.started == [] and scheduler.status()["dream_schedule"]["last"] is None
    clock.now = NOON + timedelta(minutes=10)
    scheduler.tick()
    assert [d["trigger"] for d in dreams.started] == ["schedule"]
    status = scheduler.status()["dream_schedule"]
    assert status["last"]["status"] == "started" and "超过 48 小时" in status["last"]["reason"]
    assert status["last"]["dream_id"] == dreams.started[0]["id"]
    assert status["last_date"] is None and status["next_run_at"] == "2026-11-29T03:00:00", "不占用定时名额"
    # 刚发起过，后面的检查不会再发起
    clock.now = NOON + timedelta(minutes=30)
    scheduler.tick()
    assert len(dreams.started) == 1


def test_overdue_dream_starts_when_never_dreamed_and_after_missed_time(make_scheduler):
    # 从没整理过：第一次检查就发起
    never = FakeDreams(now=NOON)
    scheduler, clock, _, _ = make_scheduler(settings=make_settings(dream=True), dreams=never, now=NOON)
    clock.now = NOON + timedelta(minutes=10)
    scheduler.tick()
    assert len(never.started) == 1
    scheduler.stop()

    # 休眠错过了 3 点：定时那次不补跑，随后的兜底检查发起
    missed = FakeDreams(dreams=[old_dream(72)], now=NOON)
    scheduler2, clock2, _, _ = make_scheduler(settings=make_settings(dream=True), dreams=missed, now=T0)
    clock2.now = NOON
    scheduler2.tick()
    assert missed.started == [] and "不补跑" in scheduler2.status()["dream_schedule"]["last"]["reason"]
    clock2.now = NOON + timedelta(seconds=1)
    scheduler2.tick()
    assert len(missed.started) == 1 and scheduler2.status()["dream_schedule"]["last"]["status"] == "started"


@pytest.mark.parametrize("dreams, enabled", [
    (FakeDreams(dreams=[old_dream(47)]), True),                                         # 还没到 48 小时
    (FakeDreams(dreams=[old_dream(49)], candidates=False), True),                       # 没有新对话
    (FakeDreams(dreams=[old_dream(49)], active={"id": "drm_x", "status": "running"}), True),
    (FakeDreams(dreams=[old_dream(49, applied_at=None)]), True),                        # 上次结果还没处理
    (FakeDreams(dreams=[old_dream(49, id="drm_new", archived_at="x", created_at=NOON.isoformat())]), True),  # 刚放弃的也算整理过
    (FakeDreams(dreams=[old_dream(49)]), False),                                        # 开关关着
])
def test_overdue_dream_does_not_start_or_record(make_scheduler, dreams, enabled):
    scheduler, clock, _, _ = make_scheduler(settings=make_settings(dream=enabled), dreams=dreams, now=NOON)
    for minutes in (10, 20):
        clock.now = NOON + timedelta(minutes=minutes)
        scheduler.tick()
    assert dreams.started == [] and scheduler.status()["dream_schedule"]["last"] is None


def test_overdue_check_waits_after_schedule_is_turned_on(make_scheduler):
    dreams = FakeDreams(dreams=[old_dream(49)], now=NOON)
    scheduler, clock, box, _ = make_scheduler(settings=make_settings(dream=False), dreams=dreams, now=NOON)
    clock.now = NOON + timedelta(hours=1)
    scheduler.tick()
    box["settings"] = make_settings(dream=True)
    clock.now += timedelta(seconds=1)
    scheduler.tick()
    assert dreams.started == [], "刚打开开关不会立刻发起"
    clock.now += timedelta(minutes=10)
    scheduler.tick()
    assert len(dreams.started) == 1


# ── 接口与服务生命周期 ─────────────────────────────────────────────────────────

def test_schedule_api_and_lifespan(tmp_path):
    workspace = Workspace(_root=tmp_path)
    with TestClient(create_app(workspace), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        scheduler = get_scheduler(workspace)
        assert scheduler.running, "Web 服务启动时每个工作空间都启动调度器"
        body = client.get("/v1/schedule/status").json()
        assert body["heartbeat"]["enabled"] is True and body["heartbeat"]["next_run_at"]
        assert body["heartbeat"]["history"] == [] and body["heartbeat"]["file_exists"] is True
        dream = body["dream_schedule"]
        assert dream["enabled"] is True and dream["time"] == "03:00", "定时整理默认开启"
        assert dream["next_run_at"] and dream["last_date"] is None and dream["last"] is None

        ran = []
        scheduler.heartbeat_runner = lambda ws: ran.append(ws) or {"status": "skipped", "tasks": [], "result": "", "reason": "没有任务"}
        res = client.post("/v1/schedule/heartbeat/run").json()
        assert res["started"] is True
        wait_heartbeat(scheduler)
        assert ran == [workspace]
        history = client.get("/v1/schedule/status").json()["heartbeat"]["history"]
        assert history[0]["status"] == "skipped" and history[0]["reason"] == "没有任务"
    assert not scheduler.running, "服务退出时调度器停止"
    assert scheduler_module._key(workspace) not in scheduler_module._registry


def test_real_heartbeat_skips_template_without_calling_model(tmp_path):
    """默认模板里没有任务条目：执行一次心跳也不会调用模型。"""
    from qrclaw.heartbeat import ensure_heartbeat_file, run_heartbeat

    workspace = Workspace(_root=tmp_path)
    assert ensure_heartbeat_file(workspace) is True and ensure_heartbeat_file(workspace) is False
    called = []
    record = run_heartbeat(workspace, run_fn=lambda *a, **k: called.append(a))
    assert record["status"] == "skipped" and called == []

    workspace.heartbeat_file.write_text("# 任务\n\n- 检查磁盘空间\n- 汇总日志\n", encoding="utf-8")
    record = run_heartbeat(workspace, run_fn=lambda task, ws, agent_id, **_: (f"已完成：{agent_id}", None))
    assert record["status"] == "done" and record["tasks"] == ["检查磁盘空间", "汇总日志"]
    assert record["result"] == "已完成：heartbeat"
    state = json.dumps(record, ensure_ascii=False)
    assert "检查磁盘空间" in state
