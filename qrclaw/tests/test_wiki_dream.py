"""记忆整理（做梦）：用按剧本调用工具的假模型，验证代码编排的工作流、两个 Agent、检查、切换与放弃。"""
import json
import os
import threading
import time
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from qrclaw.memory.wiki import WikiMemory
from qrclaw.memory.wiki.extraction.config import ExtractionConfig
from qrclaw.memory.wiki.extraction.schemas import ConsolidatePageSchema
from qrclaw.providers.base import LLMResponse, ToolCall
from qrclaw.server.app import create_app
from qrclaw.tools import dream_tools
from qrclaw.tools.registry import AgentType, execute, get_schemas
from qrclaw.workspace import Workspace


# ── 假模型 ────────────────────────────────────────────────────────────────────

def call(tool, **arguments):
    return ToolCall(id=f"call-{tool}-{time.monotonic_ns()}", name=tool, arguments=json.dumps(arguments, ensure_ascii=False))


def reply(*calls, text=""):
    return LLMResponse(content=text, tool_calls=list(calls), prompt_tokens=10, completion_tokens=5)


class ScriptedLLM:
    """按角色和会话取下一步剧本；剧本可以是响应、异常，或接收消息列表的函数。"""

    def __init__(self, scripts):
        self.scripts = {key: list(steps) for key, steps in scripts.items()}
        self.seen = []

    def chat(self, messages, tools=None, **_):
        system, task = messages[0]["content"], messages[1]["content"]
        role = "organizer" if "**整理员**" in system else next(key for key in self.scripts if key != "organizer" and key in task)
        self.seen.append((role, [t["function"]["name"] for t in tools or []], messages))
        step = self.scripts[role].pop(0) if self.scripts[role] else reply(text="完成")
        if isinstance(step, Exception):
            raise step
        return step(messages) if callable(step) else step


# ── 测试环境 ──────────────────────────────────────────────────────────────────

@pytest.fixture
def env(tmp_path, monkeypatch):
    memory = WikiMemory.for_workspace(tmp_path / "memory")
    worker = memory.repair_worker
    monkeypatch.setattr(worker, "resume", lambda: None)
    worker.config = ExtractionConfig(idle_seconds=0, cooldown_seconds=0)
    worker.runner.llm_analyzer = MagicMock()
    worker.runner.llm_analyzer.consolidate.return_value = ConsolidatePageSchema(content="重建", tags=[], related=[])
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    yield memory, sessions
    worker.close()


def session_file(sessions, session_id, messages, title="", age_days=0):
    path = sessions / f"{session_id}.json"
    path.write_text(json.dumps({"title": title, "messages": messages}, ensure_ascii=False), encoding="utf-8")
    stamp = time.time() - age_days * 86400
    os.utime(path, (stamp, stamp))
    return path


def seed(memory, sessions):
    """原库：一页带来源的偏好、两页重复的笔记；两个会话，其中 s2 已被压缩，早期原文只在来源记录里。"""
    sources = memory.provenance.capture([{"uuid": "p1", "role": "user", "content": "回答用中文"}], "旧会话")
    memory.save_page("偏好", "回答用中文", description="用户偏好", tags=["偏好"], source_ids=[s["id"] for s in sources])
    memory.provenance.baseline(memory.get_page("偏好"))
    memory.save_page("旧笔记A", "qrclaw 用 FastAPI", description="技术栈")
    memory.save_page("旧笔记B", "qrclaw 后端是 FastAPI", description="技术栈重复")
    session_file(sessions, "s1", [{"uuid": "a", "role": "user", "content": "以后代码注释都用中文"},
                                  {"uuid": "b", "role": "assistant", "content": "好的"}], title="注释语言")
    memory.provenance.capture([{"uuid": "c", "role": "user", "content": "我用 uv 管理依赖"}], "s2")
    session_file(sessions, "s2", [{"role": "assistant", "content": "[SUMMARY] 以下是之前对话的结构化摘要：讨论依赖"},
                                  {"uuid": "d", "role": "user", "content": "继续"}], title="依赖管理")


def happy_script():
    def read_s2(messages):
        # 压缩前的原文来自来源记录，必须出现在分析员读到的记录里。
        assert "我用 uv 管理依赖" in messages[-1]["content"]
        return reply(call("memory_create", name="项目依赖", description="依赖管理方式", content="qrclaw 用 uv 管理依赖", tags=["qrclaw"]))
    return {
        "s1": [reply(call("transcript_read")), reply(call("memory_search", query="中文")),
               reply(call("memory_str_replace", name="偏好", old_str="回答用中文", new_str="回答和代码注释都用中文")),
               reply(text="更新了「偏好」")],
        "s2": [reply(call("transcript_read")), read_s2, reply(text="新建了「项目依赖」")],
        "organizer": [reply(call("memory_list"), call("transcript_read")),
                      reply(call("memory_mark_merged", name="旧笔记B", target="旧笔记A")),
                      reply(text="把旧笔记B 并进了旧笔记A")],
    }


def run_dream(memory, script, session_ids=("s1", "s2"), instructions=""):
    memory.dreams.llm = ScriptedLLM(script)
    dream = memory.dreams.start(list(session_ids), instructions, background=False)
    return memory.dreams.run(dream["id"]), memory.dreams.llm


# ── 工作流 ────────────────────────────────────────────────────────────────────

def test_full_dream_runs_analyzers_then_organizer_and_applies(env):
    memory, sessions = env
    seed(memory, sessions)
    dream, llm = run_dream(memory, happy_script(), instructions="关注语言偏好")
    assert dream["status"] == "completed" and dream["stage"] == "done"
    assert [s["status"] for s in dream["sessions"]] == ["done", "done"]
    assert dream["organizer"]["summary"] == "把旧笔记B 并进了旧笔记A"
    assert dream["usage"]["input_tokens"] > 0
    check = dream["check"]
    assert check["added"] == ["项目依赖"] and check["changed"] == ["偏好"] and check["merged"] == {"旧笔记B": "旧笔记A"}
    # 角色只看到自己的工具；整理员调用分析员工具被拒绝，并记进过程记录。
    analyzer_tools = next(tools for role, tools, _ in llm.seen if role == "s1")
    organizer_tools = next(tools for role, tools, _ in llm.seen if role == "organizer")
    assert "transcript_read" in analyzer_tools and "memory_mark_merged" not in analyzer_tools
    assert "memory_mark_merged" in organizer_tools and "transcript_read" not in organizer_tools
    steps = memory.dreams.steps(dream["id"], "organizer")
    assert steps["steps"][0]["tools"][1]["result"] == "错误：你没有工具 transcript_read"
    assert memory.dreams.steps(dream["id"], "analyzer-01")["changes"] == [{"action": "update", "page": "偏好"}]
    # 任务说明里带上了整理方向。
    assert "关注语言偏好" in llm.seen[0][2][1]["content"]
    # 运行期间原库不变。
    assert memory.get_page("偏好").content == "回答用中文" and memory.page_exists("旧笔记B")
    assert memory.dreams.page(dream["id"], "偏好")["new"]["content"] == "回答和代码注释都用中文"

    memory.save_page("整理期间新增", "新知识", description="整理期间写入")
    preview = memory.dreams.apply_preview(dream["id"])
    assert preview["changed_since_start"] == ["整理期间新增"]
    result = memory.dreams.apply(dream["id"])
    assert result["backup"]["reason"] == "记忆整理前自动保存"
    page = memory.get_page("偏好")
    assert page.content == "回答和代码注释都用中文" and page.status == "legacy" and page.source_ids == []
    assert memory.retrievable(page)
    assert memory.get_page("项目依赖").content == "qrclaw 用 uv 管理依赖"
    assert not memory.page_exists("旧笔记B") and memory.page_exists("整理期间新增") and memory.page_exists("旧笔记A")
    state = memory.provenance.read()
    assert "旧笔记B" not in state["deleted_pages"] and "偏好" not in state["baselines"]
    assert memory.history.list("偏好")[0]["actor"] == "dream"
    assert sorted(e["name"] for e in json.loads((memory.memory_dir / "index.json").read_text())["pages"]) == [
        "偏好", "整理期间新增", "旧笔记A", "项目依赖"]
    with pytest.raises(RuntimeError):
        memory.dreams.apply(dream["id"])
    # 不满意可以整体退回到整理前。
    memory.store_versions.restore(result["backup"]["id"])
    assert memory.get_page("偏好").content == "回答用中文" and memory.page_exists("旧笔记B")


def test_failed_analyzer_is_recorded_and_others_continue(env):
    memory, sessions = env
    seed(memory, sessions)
    script = happy_script()
    script["s1"] = [RuntimeError("模型超时")]
    dream, _ = run_dream(memory, script)
    assert dream["status"] == "completed"
    assert [(s["status"], s["error"]) for s in dream["sessions"]] == [("failed", "模型超时"), ("done", None)]
    assert dream["check"]["added"] == ["项目依赖"]


def test_failed_organizer_keeps_analyzer_results_as_partial(env):
    """整理员出错但分析员改过页面：任务照常检查并完成，标为部分完成，分析员的成果可以切换。"""
    memory, sessions = env
    seed(memory, sessions)
    script = happy_script()
    script["organizer"] = [RuntimeError("整理崩了")]
    dream, _ = run_dream(memory, script)
    assert dream["status"] == "completed" and dream["stage"] == "done" and dream["error"] is None
    assert dream["partial_reason"] == "整理员运行失败：整理崩了"
    assert dream["organizer"]["status"] == "failed" and dream["organizer"]["error"] == "整理崩了"
    assert dream["check"]["added"] == ["项目依赖"] and dream["check"]["changed"] == ["偏好"] and dream["check"]["merged"] == {}
    assert memory.dreams.page(dream["id"], "项目依赖")["new"] is not None
    assert memory.dreams.list()[0]["partial_reason"] == "整理员运行失败：整理崩了"
    assert memory.dreams.apply_preview(dream["id"])["check"] == dream["check"]
    memory.dreams.apply(dream["id"])
    assert memory.get_page("项目依赖").content == "qrclaw 用 uv 管理依赖"
    assert memory.get_page("偏好").content == "回答和代码注释都用中文" and memory.page_exists("旧笔记B")
    memory.dreams.archive(dream["id"])
    assert not (memory.dreams._dir(dream["id"]) / "pages").exists()


def test_failed_organizer_without_analyzer_changes_fails_the_dream_but_keeps_the_copy(env):
    """分析员一处都没改、整理员又出错：没有成果可保留，整次失败；副本保留可查看，可以放弃。"""
    memory, sessions = env
    seed(memory, sessions)
    script = {"s1": [reply(call("transcript_read")), reply(text="没有要记的")], "s2": [reply(text="没有要记的")],
              "organizer": [RuntimeError("整理崩了")]}
    dream, _ = run_dream(memory, script)
    assert dream["status"] == "failed" and "整理崩了" in dream["error"]
    assert dream["partial_reason"] is None and dream["organizer"]["status"] == "failed"
    assert [s["changes"] for s in dream["sessions"]] == [0, 0]
    assert memory.dreams.page(dream["id"], "偏好")["new"] is not None
    with pytest.raises(RuntimeError):
        memory.dreams.apply(dream["id"])
    memory.dreams.archive(dream["id"])
    assert not (memory.dreams._dir(dream["id"]) / "pages").exists()


def test_cancel_stops_before_the_next_step(env, monkeypatch):
    memory, sessions = env
    seed(memory, sessions)
    monkeypatch.setattr(memory.dreams.settings, "dream_parallel", 1)  # 每组一个：取消后下一组不再开始
    holder = {}

    def first(messages):
        memory.dreams.cancel(holder["id"])
        return reply(call("transcript_read"))
    memory.dreams.llm = ScriptedLLM({"s1": [first], "s2": [], "organizer": []})
    holder["id"] = memory.dreams.start(["s1", "s2"], background=False)["id"]
    dream = memory.dreams.run(holder["id"])
    assert dream["status"] == "canceled" and dream["sessions"][0]["status"] == "canceled"
    assert dream["sessions"][1]["status"] == "pending"


def test_analyzers_run_in_parallel_groups(env, monkeypatch):
    """同一组的分析员同时跑；一组全部跑完才开始下一组；给整理员的总结按会话顺序。"""
    memory, sessions = env
    seed(memory, sessions)
    session_file(sessions, "s3", [{"uuid": "e", "role": "user", "content": "部署用 Docker"}], title="部署方式")
    monkeypatch.setattr(memory.dreams.settings, "dream_parallel", 2)
    both_started = threading.Barrier(2, timeout=5)
    finished = []

    def first_group(key):
        def step(messages):
            both_started.wait()  # 只有 s1、s2 同时在跑才能过这道关，串行会超时
            return reply(text=f"{key} 完成")
        return step

    def third(messages):
        assert sorted(finished) == ["s1", "s2"], "第二组要等第一组全部跑完"
        return reply(text="s3 完成")

    class Recording(ScriptedLLM):
        def chat(self, messages, tools=None, **_):
            response = super().chat(messages, tools=tools)
            task = messages[1]["content"]
            finished.extend(key for key in ("s1", "s2") if key in task and response.content)
            return response
    memory.dreams.llm = Recording({"s1": [first_group("s1")], "s2": [first_group("s2")], "s3": [third], "organizer": []})
    dream = memory.dreams.run(memory.dreams.start(["s1", "s2", "s3"], background=False)["id"])
    assert dream["status"] == "completed"
    assert [s["status"] for s in dream["sessions"]] == ["done", "done", "done"]
    organizer_task = next(m for role, _, m in memory.dreams.llm.seen if role == "organizer")[1]["content"]
    assert organizer_task.index("s1 完成") < organizer_task.index("s2 完成") < organizer_task.index("s3 完成")


def test_parallel_edits_to_one_page_are_not_lost(tmp_path):
    """两个分析员同时改同一页的不同段落：读改写在锁里完成，两处改动都在。"""
    pages = tmp_path / "copy"
    pages.mkdir()
    shared = dream_tools.DreamToolContext(pages_dir=pages).lock
    dream_tools.set_context(dream_tools.DreamToolContext(pages_dir=pages, lock=shared))
    try:
        execute("memory_create", json.dumps({"name": "页", "description": "d", "content": "\n".join(f"第{i}段" for i in range(40))}))
    finally:
        dream_tools.set_context(None)
    gate = threading.Barrier(2, timeout=5)
    results = []

    def analyst(numbers):
        dream_tools.set_context(dream_tools.DreamToolContext(pages_dir=pages, lock=shared))
        try:
            gate.wait()
            for i in numbers:
                results.append(execute("memory_str_replace", json.dumps({"name": "页", "old_str": f"第{i}段", "new_str": f"第{i}段已改"})))
        finally:
            dream_tools.set_context(None)
    threads = [threading.Thread(target=analyst, args=(range(start, 40, 2),)) for start in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert all(r.startswith("已修改") for r in results) and len(results) == 40
    dream_tools.set_context(dream_tools.DreamToolContext(pages_dir=pages))
    try:
        content = json.loads(execute("memory_read", json.dumps({"name": "页", "limit": 400})))["content"]
    finally:
        dream_tools.set_context(None)
    assert content.count("已改") == 40


def test_max_steps_counts_as_done_for_analyzers_and_incomplete_for_organizer(env, monkeypatch):
    """分析员步数用完仍算跑完；整理员步数用完记为没整理完，任务照常完成，标为部分完成，已做的整理保留。"""
    memory, sessions = env
    seed(memory, sessions)
    monkeypatch.setattr(memory.dreams.settings, "dream_max_steps", 2)
    script = happy_script()
    script["s1"] = [reply(call("transcript_read"))] * 5
    dream, _ = run_dream(memory, script)  # 整理员剧本要 3 步，第 2 步做完合并后被步数上限截断
    assert dream["sessions"][0]["status"] == "done" and "上限" in dream["sessions"][0]["summary"]
    assert dream["organizer"]["status"] == "incomplete" and dream["organizer"]["steps"] == 2
    assert dream["status"] == "completed" and dream["stage"] == "done" and dream["error"] is None
    assert dream["partial_reason"] == "整理员达到 2 步上限，没有整理完"
    assert dream["check"]["merged"] == {"旧笔记B": "旧笔记A"}
    memory.dreams.apply(dream["id"])
    assert not memory.page_exists("旧笔记B")


def test_partial_reason_in_list_and_old_records_without_it(env):
    """新任务的 partial_reason 为 null；旧记录没有这个字段时 get 和 list 都按 null 处理。"""
    memory, sessions = env
    seed(memory, sessions)
    dream, _ = run_dream(memory, happy_script())
    assert dream["partial_reason"] is None and dream["organizer"]["status"] == "done"
    assert memory.dreams.list()[0]["partial_reason"] is None
    path = memory.dreams._dir(dream["id"]) / "dream.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw.pop("partial_reason")
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    assert memory.dreams.get(dream["id"])["partial_reason"] is None
    assert memory.dreams.list()[0]["partial_reason"] is None
    memory.dreams.apply(dream["id"])  # 旧记录照常可以切换


def test_check_resolves_merge_markers_and_restores_bad_pages(env):
    memory, sessions = env
    seed(memory, sessions)
    memory.save_page("会被删", "临时", description="x")
    script = {"s1": [reply(text="无")], "s2": [reply(text="无")], "organizer": []}
    memory.dreams.llm = ScriptedLLM(script)
    dream = memory.dreams.start(["s1", "s2"], background=False)
    memory.dreams._prepare(dream["id"])
    pages = memory.dreams._dir(dream["id"]) / "pages"
    dream_tools.set_context(dream_tools.DreamToolContext(pages_dir=pages))
    try:
        assert execute("memory_mark_merged", json.dumps({"name": "旧笔记B", "target": "旧笔记A"})).startswith("已把")
        assert execute("memory_create", json.dumps({"name": "链头", "description": "d", "content": "x"})).startswith("已新建")
        assert execute("memory_mark_merged", json.dumps({"name": "链头", "target": "旧笔记B"})).startswith("错误")
    finally:
        dream_tools.set_context(None)
    (pages / "偏好.md").write_text("---\nrevision: -1\n---\n坏的", encoding="utf-8")
    (pages / "孤儿.md").write_text("已合并到 [[不存在的页]]", encoding="utf-8")
    memory.delete_page("会被删")
    check = memory.dreams.check(dream["id"])
    assert check["merged"] == {"旧笔记B": "旧笔记A"}
    assert memory.dreams.page(dream["id"], "偏好")["new"]["content"] == "回答用中文"
    details = {p["page"]: p["detail"] for p in check["problems"]}
    assert "无法解析" in details["偏好"] and "目标页不存在" in details["孤儿"] and "已被你删除" in details["会被删"]
    assert not (pages / "孤儿.md").exists() and not (pages / "会被删.md").exists()


# ── 工具与边界 ────────────────────────────────────────────────────────────────

def test_dream_tools_only_touch_the_copy(env, tmp_path):
    memory, _ = env
    pages = tmp_path / "copy"
    pages.mkdir()
    transcript = tmp_path / "t.md"
    transcript.write_text("x" * 1200, encoding="utf-8")
    dream_tools.set_context(dream_tools.DreamToolContext(pages_dir=pages, transcript=transcript, page_max_bytes=600))
    try:
        for bad in ("../越界", "a/b", "x\ny", " 空格"):
            assert execute("memory_create", json.dumps({"name": bad, "description": "d", "content": "c"})).startswith("错误")
        assert not (tmp_path / "越界.md").exists()
        assert execute("memory_create", json.dumps({"name": "页", "description": "d", "content": "甲乙甲"})).startswith("已新建")
        assert "出现了 2 次" in execute("memory_str_replace", json.dumps({"name": "页", "old_str": "甲", "new_str": "丙"}))
        assert "超过" in execute("memory_str_replace", json.dumps({"name": "页", "old_str": "乙", "new_str": "长" * 400}))
        assert "不存在" in execute("memory_read", json.dumps({"name": "没有"}))
        execute("memory_create", json.dumps({"name": "部署", "description": "部署方式", "content": "qrclaw 用 Docker 部署到服务器"}))
        found = json.loads(execute("memory_search", json.dumps({"query": "Docker 服务器"})))["pages"]
        assert found[0]["name"] == "部署" and "Docker" in found[0]["snippet"], "多个关键词也要能找到"
        first = json.loads(execute("transcript_read", json.dumps({"limit": 1000})))
        assert first["next_offset"] == 1000
        assert json.loads(execute("transcript_read", json.dumps({"offset": 1000})))["next_offset"] is None
    finally:
        dream_tools.set_context(None)
    assert execute("memory_list", "{}").startswith("错误")


def test_main_and_sub_agents_cannot_see_dream_tools():
    for agent in (AgentType.MAIN, AgentType.SUB):
        names = {schema["function"]["name"] for schema in get_schemas(agent)}
        assert not names & {"memory_list", "memory_create", "memory_mark_merged", "transcript_read"}


def test_candidates_default_to_recent_main_sessions_and_only_one_dream_runs(env):
    memory, sessions = env
    session_file(sessions, "新", [{"uuid": "1", "role": "user", "content": "最近的"}])
    session_file(sessions, "旧", [{"uuid": "2", "role": "user", "content": "很久以前"}], age_days=30)
    session_file(sessions, "sub-step-1-x", [{"uuid": "3", "role": "user", "content": "子任务"}])
    session_file(sessions, "空", [])
    assert [(c["id"], c["selected"]) for c in memory.dreams.candidates()] == [("新", True), ("旧", False)]
    with pytest.raises(ValueError):
        memory.dreams.start(["sub-step-1-x"], background=False)
    dream = memory.dreams.start(None, background=False)
    assert [s["id"] for s in dream["sessions"]] == ["新"]
    with pytest.raises(RuntimeError):
        memory.dreams.start(None, background=False)
    memory.dreams.recover()
    assert memory.dreams.get(dream["id"])["status"] == "failed"


def test_dream_api_runs_in_background_and_applies(env, tmp_path):
    memory, sessions = env
    seed(memory, sessions)
    memory.dreams.llm = ScriptedLLM(happy_script())
    with TestClient(create_app(Workspace(_root=tmp_path)), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        candidates = client.get("/v1/wiki/dreams/candidates").json()["items"]
        assert {c["id"] for c in candidates if c["selected"]} == {"s1", "s2"}
        started = client.post("/v1/wiki/dreams", json={"session_ids": ["s1", "s2"]}).json()
        thread = memory.dreams._threads.get(started["id"])
        if thread:
            thread.join(10)
        detail = client.get(f"/v1/wiki/dreams/{started['id']}").json()
        assert detail["status"] == "completed"
        assert client.get(f"/v1/wiki/dreams/{started['id']}/steps/analyzer-02").json()["status"] == "done"
        assert client.get(f"/v1/wiki/dreams/{started['id']}/steps/../x").status_code in (400, 404)
        assert client.get(f"/v1/wiki/dreams/{started['id']}/pages/项目依赖").json()["current"] is None
        assert client.get(f"/v1/wiki/dreams/{started['id']}/apply-preview").json()["changed_since_start"] == []
        assert client.post(f"/v1/wiki/dreams/{started['id']}/cancel").status_code == 409
        assert client.post(f"/v1/wiki/dreams/{started['id']}/apply", json={}).status_code == 200
        assert client.get("/v1/wiki/pages/项目依赖").status_code == 200
        assert client.post(f"/v1/wiki/dreams/{started['id']}/archive").json()["archived_at"]
        assert client.get("/v1/wiki/dreams").json()["items"] == []
        assert client.get("/v1/wiki/dreams/drm_bad").status_code == 400


# ── 发起前预检 ────────────────────────────────────────────────────────────────

@pytest.fixture
def sized(env, monkeypatch):
    """token 数按字符数算，结果可以精确核对；上下文上限固定为 10 万。"""
    import qrclaw.config as config_module
    from qrclaw.memory.wiki import dream as dream_module
    monkeypatch.setattr(dream_module, "count_text_tokens", len)
    monkeypatch.setattr(config_module.settings.llm, "max_tokens", 100000)
    memory, sessions = env
    seed(memory, sessions)
    return memory, sessions, config_module.settings


def store_files(memory, names):
    return [memory.pages_dir / f"{name}.md" for name in names]


def test_preflight_counts_the_same_pages_as_the_copy(sized):
    """统计范围和复制到副本的一致：被标记删除的、无法解析的页面都不算。"""
    memory, _, _ = sized
    memory.save_page("会被删", "临时", description="x")
    kept = memory._page_path("会被删").read_bytes()
    memory.delete_page("会被删")
    memory._page_path("会被删").write_bytes(kept)  # 文件还在，但已标记删除
    (memory.pages_dir / "坏页.md").write_text("---\nrevision: -1\n---\n坏的", encoding="utf-8")
    result = memory.dreams.preflight([])
    files = store_files(memory, ["偏好", "旧笔记A", "旧笔记B"])
    texts = [path.read_text(encoding="utf-8") for path in files]
    assert result["store"] == {"pages": 3, "bytes": sum(path.stat().st_size for path in files),
                               "tokens": sum(len(text) for text in texts)}
    dream = memory.dreams.start(["s1"], background=False)
    memory.dreams._prepare(dream["id"])
    base = sorted(memory.dreams._dir(dream["id"]).joinpath("base").glob("*.md"))
    assert [path.stem for path in base] == sorted(["偏好", "旧笔记A", "旧笔记B"])
    assert sum(path.stat().st_size for path in base) == result["store"]["bytes"]


def test_preflight_levels_and_limits(sized, monkeypatch):
    memory, _, settings = sized
    ok = memory.dreams.preflight()
    assert set(ok) == {"level", "messages", "store", "limits", "sessions", "estimate"}
    assert ok["level"] == "ok" and ok["messages"] == []
    assert ok["limits"] == {"warn_pages": 60, "warn_bytes": 307200, "max_tokens": 40000, "context_tokens": 100000}
    store = ok["store"]

    # 页面数超过提醒线
    monkeypatch.setattr(settings.memory, "dream_warn_pages", 2)
    warn = memory.dreams.preflight()
    assert warn["level"] == "warn" and len(warn["messages"]) == 1
    assert "3 个页面" in warn["messages"][0] and "提醒线（2 个）" in warn["messages"][0] and "仍然可以发起" in warn["messages"][0]
    assert warn["limits"]["warn_pages"] == 2

    # 字节数超过提醒线
    monkeypatch.setattr(settings.memory, "dream_warn_pages", 60)
    monkeypatch.setattr(settings.memory, "dream_warn_bytes", 100)
    warn = memory.dreams.preflight()
    assert warn["level"] == "warn" and len(warn["messages"]) == 1
    assert "KB" in warn["messages"][0] and "提醒线" in warn["messages"][0] and "可能整理不完" in warn["messages"][0]

    # 两条都超：各说一句
    monkeypatch.setattr(settings.memory, "dream_warn_pages", 1)
    assert len(memory.dreams.preflight()["messages"]) == 2

    # 预估 token 超过 上下文上限 × 比例：拒绝；上限每次现读，比例改了立即生效
    monkeypatch.setattr(settings.memory, "dream_max_context_ratio", 0.001)
    blocked = memory.dreams.preflight()
    assert blocked["limits"]["max_tokens"] == 100 and store["tokens"] > 100
    assert blocked["level"] == "blocked" and len(blocked["messages"]) == 1
    assert "记忆库太大" in blocked["messages"][0] and "读不完" in blocked["messages"][0]
    assert "上限（约 100 token）" in blocked["messages"][0]
    monkeypatch.setattr(settings.memory, "dream_max_context_ratio", 1)
    monkeypatch.setattr(settings.llm, "max_tokens", store["tokens"])
    assert memory.dreams.preflight()["level"] == "warn", "刚好等于上限不算超"


def test_readable_numbers():
    from qrclaw.memory.wiki.dream import _readable
    assert [_readable(n) for n in (38000, 194000, 485000, 100000, 9999, 0)] == [
        "3.8 万", "19.4 万", "48.5 万", "10 万", "9999", "0"]


def test_preflight_sessions_and_estimate(sized):
    memory, _, _ = sized
    titles = {item["id"]: item["title"] for item in memory.dreams.candidates()}
    s1, s2 = (len(memory.dreams.transcript(item, titles[item])[0]) for item in ("s1", "s2"))
    default = memory.dreams.preflight()
    store = default["store"]["tokens"]
    assert default["sessions"] == {"count": 2, "tokens": s1 + s2}
    assert default["estimate"]["input_tokens"] == int((s1 + 8000) * 6 + (s2 + 8000) * 6 + (store * 1.2 + 3000) * 8)
    picked = memory.dreams.preflight(["s2", "s2"])
    assert picked["sessions"] == {"count": 1, "tokens": s2}
    assert picked["estimate"]["input_tokens"] == int((s2 + 8000) * 6 + (store * 1.2 + 3000) * 8)
    empty = memory.dreams.preflight([])
    assert empty["sessions"] == {"count": 0, "tokens": 0}
    assert empty["estimate"]["input_tokens"] == int((store * 1.2 + 3000) * 8)
    with pytest.raises(ValueError, match="找不到会话：没有这个"):
        memory.dreams.preflight(["s1", "没有这个"])


def test_start_refuses_when_store_is_too_large(sized, monkeypatch):
    """太大时三种发起方式都走 start，都被拒绝且不建任务目录；提醒档不拦截；已有整理在跑时先报那个。"""
    from qrclaw.memory.wiki.dream import DreamTooLarge
    memory, _, settings = sized
    monkeypatch.setattr(settings.memory, "dream_max_context_ratio", 0.001)
    expected = memory.dreams.preflight()["messages"][0]
    for trigger in ("manual", "schedule", "chat"):
        with pytest.raises(DreamTooLarge) as caught:
            memory.dreams.start(["s1"], background=False, trigger=trigger)
        assert isinstance(caught.value, ValueError) and str(caught.value) == expected
    assert not memory.dreams.root.exists() or not list(memory.dreams.root.glob("drm_*"))

    monkeypatch.setattr(settings.memory, "dream_max_context_ratio", 0.4)
    monkeypatch.setattr(settings.memory, "dream_warn_pages", 1)
    assert memory.dreams.preflight()["level"] == "warn"
    dream = memory.dreams.start(["s1"], background=False)
    assert dream["partial_reason"] is None
    monkeypatch.setattr(settings.memory, "dream_max_context_ratio", 0.001)
    with pytest.raises(RuntimeError):
        memory.dreams.start(["s2"], background=False)


def test_preflight_api_and_start_rejection(sized, tmp_path, monkeypatch):
    memory, _, _ = sized
    with TestClient(create_app(Workspace(_root=tmp_path)), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        import qrclaw.config as config_module  # 启动时可能重新加载配置，进入后再改当前的 settings
        monkeypatch.setattr(config_module.settings.llm, "max_tokens", 100000)
        result = client.post("/v1/wiki/dreams/preflight", json={}).json()
        assert set(result) == {"level", "messages", "store", "limits", "sessions", "estimate"}
        assert set(result["store"]) == {"pages", "bytes", "tokens"}
        assert set(result["limits"]) == {"warn_pages", "warn_bytes", "max_tokens", "context_tokens"}
        assert set(result["sessions"]) == {"count", "tokens"} and set(result["estimate"]) == {"input_tokens"}
        assert result["level"] == "ok" and result["sessions"]["count"] == 2
        assert client.post("/v1/wiki/dreams/preflight", json={"session_ids": None}).json() == result
        assert client.post("/v1/wiki/dreams/preflight").json() == result
        assert client.post("/v1/wiki/dreams/preflight", json={"session_ids": ["s1"]}).json()["sessions"]["count"] == 1
        assert client.post("/v1/wiki/dreams/preflight", json={"session_ids": []}).json()["sessions"]["count"] == 0
        missing = client.post("/v1/wiki/dreams/preflight", json={"session_ids": ["x"]})
        assert missing.status_code == 400 and missing.json()["detail"] == "找不到会话：x"

        monkeypatch.setattr(config_module.settings.memory, "dream_max_context_ratio", 0.001)
        blocked = client.post("/v1/wiki/dreams/preflight", json={}).json()
        assert blocked["level"] == "blocked"
        refused = client.post("/v1/wiki/dreams", json={"session_ids": ["s1"]})
        assert refused.status_code == 400 and refused.json()["detail"] == blocked["messages"][0]
        assert client.get("/v1/wiki/dreams").json()["items"] == []
