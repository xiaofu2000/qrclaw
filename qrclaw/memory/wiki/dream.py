"""记忆整理（做梦）：代码编排的工作流 + 多个 Agent，参照 Claude 官方教程 "Dreaming with a dynamic workflow"。

    代码：预检记忆库大小（太大直接拒绝发起，接近上限时提醒）→ 挑会话 → 复制记忆库 → 拼出每个会话的完整记录
    Agent：每个会话一个分析员（按组并行，组和组之间串行；各自只看自己那个会话）
    Agent：一个整理员（合并重复、解决矛盾、修正链接）；它没跑完时保留分析员的成果，任务标为"部分完成"
    代码：检查页面、处理"已合并"标记、生成新旧对比
    你查看结果 → 切换（先自动存整库版本）/ 放弃

全程只改 memory/.dreams/<id>/pages/ 里的副本，原记忆库不受影响。每次做梦一个目录：
    dream.json      任务状态与进度（partial_reason 非空表示整理员没跑完，只保留了分析员的成果）
    base/           开始时原记忆库的快照，用于对比和还原
    pages/          新库，Agent 在这里改
    transcripts/    每个会话拼好的完整记录（只读）
    steps/          每个 Agent 的过程记录
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import shutil
import threading
import uuid

from filelock import FileLock, Timeout

from qrclaw.cancellation import get_session_token
from qrclaw.logger import get_logger
from qrclaw.memory.wiki.dream_agent import DreamCanceled, run_agent
from qrclaw.memory.wiki.dream_prompts import ANALYZER_SYSTEM, ORGANIZER_SYSTEM, analyzer_task, organizer_task
from qrclaw.memory.wiki.extraction.strategies import filter_memory_messages, message_version
from qrclaw.memory.fileio import atomic_write, atomic_write_json
from qrclaw.memory.token_utils import count_text_tokens
from qrclaw.memory.wiki.page import WikiPage, wiki_links
from qrclaw.tools import dream_tools
from qrclaw.tools.registry import AgentType

logger = get_logger("qrclaw.memory.wiki.dream")
DREAM_ID = re.compile(r"^drm_\d{8}_\d{6}_[0-9a-f]{6}$")
AGENT_NAME = re.compile(r"^(analyzer-\d{2}|organizer)$")
ACTIVE = ("pending", "running")
# 谁发起的这次整理：界面手动、每天定时、在对话里让主 Agent 发起。
TRIGGERS = ("manual", "schedule", "chat")
# 分析员运行结果 → 任务里记录的状态：步数用完也算跑完，其余异常都算失败。
RUN_STATUS = {"done": "done", "max_steps": "done", "canceled": "canceled"}
# 整理员运行结果 → 任务里记录的状态：步数用完记为"没整理完"，任务仍照常检查、可以切换。
ORGANIZER_STATUS = {"done": "done", "max_steps": "incomplete", "canceled": "canceled"}

# 预估用量的系数，来自 2026-11-28 一次真实运行（6 个会话、约 110 KB 的库）：
# 分析员最终上下文约为会话记录加 8 千 token，总输入约为最终上下文的 6 倍；整理员读完全库约 4 万 token，
# 按「全库 × 1.2 + 3 千」算它的最终上下文、总输入再乘 8。总输入是最终上下文的好几倍，因为每一步都会重发之前的全部上下文。
# 只是量级估计，实际可能相差数倍。
ANALYZER_OVERHEAD_TOKENS = 8000
ANALYZER_RESEND_FACTOR = 6
ORGANIZER_STORE_FACTOR = 1.2
ORGANIZER_OVERHEAD_TOKENS = 3000
ORGANIZER_RESEND_FACTOR = 8


class DreamTooLarge(ValueError):
    """记忆库太大，整理员读不完，拒绝发起。"""


def _same_content(a: WikiPage, b: WikiPage) -> bool:
    """正文、摘要、标签、关联都一样，就算没改。"""
    return (a.content, a.description, a.tags, a.related) == (b.content, b.description, b.tags, b.related)


def _readable(number: int | float) -> str:
    """好读的数字：一万以上写成「3.8 万」，以下原样。"""
    if number < 10000:
        return str(int(number))
    return f"{number / 10000:.1f}".rstrip("0").rstrip(".") + " 万"


def _kb(size: int) -> str:
    """字节数写成 KB，至少 1 KB。"""
    return f"{max(1, round(size / 1024))} KB"


class WikiDreams:
    """单个工作空间的记忆整理任务。"""

    def __init__(self, memory, llm=None):
        self.memory = memory
        self.root = memory.memory_dir / ".dreams"
        self.sessions_dir = memory.memory_dir.parent / "sessions"
        self.llm = llm
        self._lock = threading.RLock()
        # 并行的分析员可能同时改同一页：每次工具调用"读页面 → 改 → 写回"在这把锁里完成。
        self._page_lock = threading.Lock()
        self._canceled: set[str] = set()
        self._threads: dict[str, threading.Thread] = {}

    @property
    def settings(self):
        """每次读最新配置：配置热更新会整体替换 settings.memory。"""
        from qrclaw.config import settings
        return settings.memory

    # ── 任务文件 ──────────────────────────────────────────────────────────────

    def _dir(self, dream_id: str) -> Path:
        if not isinstance(dream_id, str) or not DREAM_ID.match(dream_id):
            raise ValueError("无效的记忆整理 ID")
        return self.root / dream_id

    def get(self, dream_id: str) -> dict:
        path = self._dir(dream_id) / "dream.json"
        if not path.exists():
            raise FileNotFoundError("没有这次记忆整理")
        dream = json.loads(path.read_text(encoding="utf-8"))
        dream.setdefault("trigger", "manual")  # 旧版本的记录没有这个字段，都是手动发起的
        dream.setdefault("partial_reason", None)  # 旧版本的记录没有这个字段，整理员没跑完的任务当时都算失败
        return dream

    def _save(self, dream: dict) -> None:
        atomic_write_json(self._dir(dream["id"]) / "dream.json", dream)

    def _edit(self, dream_id: str, change) -> dict:
        """加锁读出任务记录，交给 change 原地修改后写回；并行的分析员都经这里更新进度。"""
        with self._lock:
            dream = self.get(dream_id)
            change(dream)
            self._save(dream)
            return dream

    def _update(self, dream_id: str, **changes) -> dict:
        return self._edit(dream_id, lambda dream: dream.update(changes))

    def list(self, include_archived: bool = False) -> list[dict]:
        """新的在前；只返回摘要。"""
        if not self.root.exists():
            return []
        result = []
        for path in self.root.glob("drm_*/dream.json"):
            try:
                dream = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue
            if dream.get("archived_at") and not include_archived:
                continue
            result.append({key: dream.get(key) for key in ("id", "status", "stage", "instructions", "created_at", "ended_at",
                                                           "applied_at", "archived_at", "usage", "error", "partial_reason")}
                          | {"session_count": len(dream.get("sessions", [])), "check": dream.get("check"),
                             "trigger": dream.get("trigger") or "manual"})
        return sorted(result, key=lambda item: item["created_at"], reverse=True)

    def active(self) -> dict | None:
        """正在排队或运行的那一次。"""
        return next((dream for dream in self.list() if dream["status"] in ACTIVE), None)

    # ── 挑会话 ────────────────────────────────────────────────────────────────

    def candidates(self) -> list[dict]:
        """候选主会话，新的在前；默认勾选上次整理以来有更新的会话，没整理过就取最近几天，最多 dream_max_sessions 个。

        正在运行（排队或执行中）的会话不算候选：它的内容还在变，等聊完再整理。
        """
        applied = [d for d in self.list(include_archived=True) if d.get("applied_at")]
        since = (datetime.fromisoformat(max(d["created_at"] for d in applied)) if applied
                 else datetime.now() - timedelta(days=self.settings.dream_recent_days))
        items = []
        if not self.sessions_dir.exists():
            return items
        for path in self.sessions_dir.glob("*.json"):
            if path.stem.startswith("sub-") or get_session_token(self.sessions_dir, path.stem) is not None:
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, OSError):
                continue
            messages = data.get("messages", []) if isinstance(data, dict) else data
            count = len(filter_memory_messages(messages))
            if not count:
                continue
            updated = datetime.fromtimestamp(path.stat().st_mtime)
            first_user = next((m.get("content") for m in messages if m.get("role") == "user" and isinstance(m.get("content"), str)), "")
            title = (data.get("title") if isinstance(data, dict) else None) or " ".join(first_user.split())[:48] or "新对话"
            items.append({"id": path.stem, "title": title, "updated_at": updated.isoformat(timespec="seconds"),
                          "message_count": count, "selected": updated >= since})
        items.sort(key=lambda item: item["updated_at"], reverse=True)
        picked = 0
        for item in items:
            if item["selected"]:
                picked += 1
                item["selected"] = picked <= self.settings.dream_max_sessions
        return items

    # ── 预检 ──────────────────────────────────────────────────────────────────

    def _store_size(self) -> dict:
        """原记忆库的大小；统计范围和 _prepare 复制到副本的一致：没被标记删除、能解析的页面。"""
        with self.memory._lock:
            deleted = self.memory.provenance.read()["deleted_pages"]
            texts = [path.read_bytes() for path in sorted(self.memory.pages_dir.glob("*.md"))
                     if path.stem not in deleted and self.memory.get_page(path.stem) is not None]
        return {"pages": len(texts), "bytes": sum(len(text) for text in texts),
                "tokens": sum(count_text_tokens(text.decode("utf-8", errors="replace")) for text in texts)}

    @staticmethod
    def _limits() -> dict:
        """提醒线与上限；模型上下文上限每次现读，配置会热更新。"""
        from qrclaw.config import settings
        context, memory = settings.llm.max_tokens, settings.memory
        return {"warn_pages": memory.dream_warn_pages, "warn_bytes": memory.dream_warn_bytes,
                "max_tokens": int(context * memory.dream_max_context_ratio), "context_tokens": context}

    @staticmethod
    def _judge(store: dict, limits: dict) -> tuple[str, list[str]]:
        """按记忆库大小判断：(ok | warn | blocked, 每条一句的说明)。"""
        if store["tokens"] > limits["max_tokens"]:
            return "blocked", [f"记忆库太大：约 {_readable(store['tokens'])} token，超过了上限（约 {_readable(limits['max_tokens'])} token），"
                               "整理员读不完。请先清理或合并不需要的页面，或把一部分内容拆到别的工作空间后再整理。"]
        tail = "这次整理可能整理不完，用量也会比较高，但仍然可以发起。"
        messages = []
        if store["pages"] > limits["warn_pages"]:
            messages.append(f"记忆库有 {store['pages']} 个页面，超过了提醒线（{limits['warn_pages']} 个），{tail}")
        if store["bytes"] > limits["warn_bytes"]:
            messages.append(f"记忆库共约 {_kb(store['bytes'])}，超过了提醒线（{_kb(limits['warn_bytes'])}），{tail}")
        return ("warn" if messages else "ok"), messages

    def preflight(self, session_ids: list[str] | None = None) -> dict:
        """发起前预检：记忆库大小与能否发起、所选会话的大小、这次大约要用多少输入 token。

        session_ids 为 None 时取默认勾选的会话；空列表也可以（只看记忆库）。
        """
        candidates = {item["id"]: item for item in self.candidates()}
        if session_ids is None:
            session_ids = [item_id for item_id, item in candidates.items() if item["selected"]]
        session_ids = list(dict.fromkeys(session_ids))
        unknown = [item for item in session_ids if item not in candidates]
        if unknown:
            raise ValueError(f"找不到会话：{', '.join(unknown)}")
        store, limits = self._store_size(), self._limits()
        level, messages = self._judge(store, limits)
        session_tokens = [count_text_tokens(self.transcript(item, candidates[item]["title"])[0]) for item in session_ids]
        analyzers = sum((tokens + ANALYZER_OVERHEAD_TOKENS) * ANALYZER_RESEND_FACTOR for tokens in session_tokens)
        organizer = (store["tokens"] * ORGANIZER_STORE_FACTOR + ORGANIZER_OVERHEAD_TOKENS) * ORGANIZER_RESEND_FACTOR
        return {"level": level, "messages": messages, "store": store, "limits": limits,
                "sessions": {"count": len(session_ids), "tokens": sum(session_tokens)},
                "estimate": {"input_tokens": int(analyzers + organizer)}}

    # ── 发起 ──────────────────────────────────────────────────────────────────

    def start(self, session_ids: list[str] | None = None, instructions: str = "", *, background: bool = True,
              trigger: str = "manual") -> dict:
        """发起一次记忆整理；同一工作空间同时只能有一次在跑，记忆库太大时拒绝（DreamTooLarge）。

        trigger 记下是谁发起的（见 TRIGGERS）。
        """
        if trigger not in TRIGGERS:
            raise ValueError(f"未知的发起方式：{trigger}")
        with self._lock:
            if self.active():
                raise RuntimeError("已有一次记忆整理正在进行")
            level, messages = self._judge(self._store_size(), self._limits())
            if level == "blocked":
                raise DreamTooLarge(messages[0])
            candidates = {item["id"]: item for item in self.candidates()}
            if session_ids is None:
                session_ids = [item_id for item_id, item in candidates.items() if item["selected"]]
            session_ids = list(dict.fromkeys(session_ids))
            if not session_ids:
                raise ValueError("没有可以整理的会话")
            if len(session_ids) > self.settings.dream_max_sessions:
                raise ValueError(f"一次最多整理 {self.settings.dream_max_sessions} 个会话")
            unknown = [item for item in session_ids if item not in candidates]
            if unknown:
                raise ValueError(f"找不到会话：{', '.join(unknown)}")
            dream_id = f"drm_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"
            self._dir(dream_id).mkdir(parents=True)
            dream = {"id": dream_id, "status": "pending", "stage": "prepare", "trigger": trigger,
                     "instructions": instructions.strip()[:4000],
                     "base_revisions": {}, "deleted_pages": [],
                     "sessions": [{"id": item, "title": candidates[item]["title"], "status": "pending", "steps": 0,
                                   "summary": "", "error": None} for item in session_ids],
                     "organizer": {"status": "pending", "steps": 0, "summary": "", "error": None},
                     "check": None, "usage": {"input_tokens": 0, "output_tokens": 0}, "error": None, "partial_reason": None,
                     "created_at": datetime.now().isoformat(), "ended_at": None, "applied_at": None, "archived_at": None}
            self._save(dream)
        if background:
            thread = threading.Thread(target=self.run, args=(dream_id,), name=f"记忆整理 {dream_id}", daemon=True)
            self._threads[dream_id] = thread
            thread.start()
        return dream

    def cancel(self, dream_id: str) -> dict:
        """请求取消；正在跑的 Agent 在下一步开始前停下。"""
        dream = self.get(dream_id)
        if dream["status"] not in ACTIVE:
            raise RuntimeError("这次记忆整理已经结束，不能取消")
        self._canceled.add(dream_id)
        return self._update(dream_id, cancel_requested=True)

    def _should_cancel(self, dream_id: str) -> bool:
        if dream_id in self._canceled:
            return True
        try:
            return bool(self.get(dream_id).get("cancel_requested"))
        except (FileNotFoundError, ValueError):
            return True

    # ── 运行 ──────────────────────────────────────────────────────────────────

    def run(self, dream_id: str) -> dict:
        """同步跑完一次记忆整理（后台线程调用；测试可以直接调用）。

        整理员没跑完但分析员有成果时照常检查并完成，partial_reason 记下原因，结果一样可以切换。
        """
        lock = FileLock(str(self.memory.memory_dir / ".wiki-dream.lock"))
        try:
            lock.acquire(timeout=0)
        except Timeout:
            return self._update(dream_id, status="failed", error="另一次记忆整理正在运行", ended_at=datetime.now().isoformat())
        try:
            self._update(dream_id, status="running", stage="prepare")
            self._prepare(dream_id)
            self._update(dream_id, stage="analyze")
            summaries = self._analyze(dream_id)
            self._update(dream_id, stage="organize")
            self._organize(dream_id, summaries)
            self._update(dream_id, stage="check")
            check = self.check(dream_id)
            return self._update(dream_id, status="completed", stage="done", check=check, ended_at=datetime.now().isoformat())
        except DreamCanceled:
            return self._update(dream_id, status="canceled", ended_at=datetime.now().isoformat())
        except Exception as exc:
            logger.warning("记忆整理 %s 失败：%s", dream_id, exc, exc_info=True)
            return self._update(dream_id, status="failed", error=str(exc), ended_at=datetime.now().isoformat())
        finally:
            lock.release()
            self._canceled.discard(dream_id)
            self._threads.pop(dream_id, None)

    def _llm(self):
        if self.llm is None:
            from qrclaw.llm_service import get_llm_service
            self.llm = get_llm_service()
        return self.llm

    def _prepare(self, dream_id: str) -> None:
        """复制记忆库到 base/ 和 pages/，并为每个会话拼出完整记录。"""
        directory = self._dir(dream_id)
        base, pages = directory / "base", directory / "pages"
        base.mkdir(exist_ok=True)
        pages.mkdir(exist_ok=True)
        (directory / "transcripts").mkdir(exist_ok=True)
        (directory / "steps").mkdir(exist_ok=True)
        with self.memory._lock:
            deleted = self.memory.provenance.read()["deleted_pages"]
            revisions = {}
            for path in sorted(self.memory.pages_dir.glob("*.md")):
                if path.stem in deleted:
                    continue
                page = self.memory.get_page(path.stem)
                if page is None:
                    continue
                shutil.copy2(path, base / path.name)
                shutil.copy2(path, pages / path.name)
                revisions[page.name] = page.revision
        dream = self.get(dream_id)
        for session in dream["sessions"]:
            text, count = self.transcript(session["id"], session["title"])
            atomic_write(directory / "transcripts" / f"{session['id']}.md", text)
            session["message_count"] = count
        dream.update(base_revisions=revisions, deleted_pages=sorted(deleted))
        with self._lock:
            self._save(dream)

    def transcript(self, session_id: str, title: str = "") -> tuple[str, int]:
        """一个会话的完整记录 = 来源记录里的有效原文（含压缩前的早期消息）+ 会话文件里还没记录的正文。"""
        sources = self.memory.provenance.session_sources(session_id)
        seen = {(s["message_id"], s["version"]) for s in sources}
        entries = [(s["role"], s["body"]) for s in sources]
        path = self.sessions_dir / f"{session_id}.json"
        if path.exists() and path.resolve().is_relative_to(self.sessions_dir.resolve()):
            data = json.loads(path.read_text(encoding="utf-8"))
            for message in filter_memory_messages(data.get("messages", []) if isinstance(data, dict) else data):
                if (message["uuid"], message_version(message["role"], message["content"])) not in seen:
                    entries.append((message["role"], message["content"]))
        lines = [f"# 会话：{title or session_id}（{session_id}）", ""]
        lines += [f"[{'用户' if role == 'user' else '助手'}] {body}\n" for role, body in entries]
        return "\n".join(lines), len(entries)

    def _run_one(self, dream_id: str, *, role: str, name: str, system_prompt: str, task: str, transcript: Path | None, on_step,
                 max_steps: int | None = None):
        """跑一个 Agent；max_steps 不传就用配置里的步数上限。"""
        directory = self._dir(dream_id)
        context = dream_tools.DreamToolContext(pages_dir=directory / "pages", transcript=transcript,
                                               page_max_bytes=self.settings.dream_page_max_bytes, lock=self._page_lock)
        return run_agent(llm=self._llm(), role=role, system_prompt=system_prompt, task=task, context=context,
                         max_steps=max_steps or self.settings.dream_max_steps, record_path=directory / "steps" / f"{name}.json",
                         should_cancel=lambda: self._should_cancel(dream_id), on_step=on_step)

    def _add_usage(self, dream: dict, usage: dict) -> None:
        for key in ("input_tokens", "output_tokens"):
            dream["usage"][key] += usage.get(key, 0)

    def _analyze(self, dream_id: str) -> list[str]:
        """每个会话一个分析员。同组的并行跑，一组跑完再跑下一组（同官方教程）；某个失败只记下原因，其他照常。"""
        dream = self.get(dream_id)
        sessions = list(enumerate(dream["sessions"]))
        size = self.settings.dream_parallel
        self._llm()  # 先在主线程建好模型服务，避免并行的分析员各建一个
        summaries: dict[int, str] = {}
        for start in range(0, len(sessions), size):
            if self._should_cancel(dream_id):
                raise DreamCanceled()
            group = sessions[start:start + size]
            with ThreadPoolExecutor(max_workers=len(group), thread_name_prefix=f"分析员 {dream_id[4:19]}") as pool:
                results = list(pool.map(lambda item: self._analyze_one(dream_id, dream, *item), group))
            if any(status == "canceled" for status, _ in results):
                raise DreamCanceled()
            summaries.update({index: summary for (index, _), (_, summary) in zip(group, results) if summary})
        return [summaries[index] for index in sorted(summaries)]

    def _analyze_one(self, dream_id: str, dream: dict, index: int, session: dict) -> tuple[str, str | None]:
        """跑一个分析员，返回 (状态, 给整理员看的总结)。"""
        transcript = self._dir(dream_id) / "transcripts" / f"{session['id']}.md"
        if not session.get("message_count"):
            self._set_session(dream_id, index, status="skipped", summary="没有可读的正文")
            return "skipped", None
        name = f"analyzer-{index + 1:02d}"
        self._set_session(dream_id, index, status="running")
        run = self._run_one(dream_id, role=AgentType.DREAM_ANALYZER, name=name, system_prompt=ANALYZER_SYSTEM,
                            task=analyzer_task(session["title"], session["id"], dream["instructions"], dream["deleted_pages"]),
                            transcript=transcript, on_step=lambda r: self._set_session(dream_id, index, steps=r.steps))
        status = RUN_STATUS.get(run.status, "failed")

        def finish(current: dict) -> None:
            current["sessions"][index].update(status=status, steps=run.steps, summary=run.summary, error=run.error,
                                              changes=len(run.changes), agent=name)
            self._add_usage(current, run.usage)
        self._edit(dream_id, finish)
        if status == "canceled":
            return status, None
        return status, f"{session['title']}：{run.summary or run.error or '没有总结'}"

    def _set_session(self, dream_id: str, index: int, **changes) -> None:
        self._edit(dream_id, lambda dream: dream["sessions"][index].update(changes))

    def _organize(self, dream_id: str, summaries: list[str]) -> None:
        """一个整理员统一整理。它没跑完时保留分析员的成果，在 partial_reason 记下原因，任务照常往下走：

        步数用完 → 整理员记为 incomplete；出错 → 记为 failed，但分析员一处都没改时没有成果可保留，整次失败。
        """
        dream = self.get(dream_id)
        self._update(dream_id, organizer=dict(dream["organizer"], status="running"))
        max_steps = self.settings.dream_max_steps

        def on_step(run):
            self._edit(dream_id, lambda current: current["organizer"].update(steps=run.steps))
        run = self._run_one(dream_id, role=AgentType.DREAM_ORGANIZER, name="organizer", system_prompt=ORGANIZER_SYSTEM,
                            task=organizer_task(dream["deleted_pages"], summaries, dream["instructions"]), transcript=None,
                            on_step=on_step, max_steps=max_steps)
        status = ORGANIZER_STATUS.get(run.status, "failed")

        def finish(current: dict) -> None:
            current["organizer"] = {"status": status, "steps": run.steps, "summary": run.summary, "error": run.error,
                                    "changes": len(run.changes)}
            self._add_usage(current, run.usage)
            if status == "incomplete":
                current["partial_reason"] = f"整理员达到 {max_steps} 步上限，没有整理完"
            elif status == "failed" and sum(item.get("changes") or 0 for item in current["sessions"]) > 0:
                current["partial_reason"] = f"整理员运行失败：{run.error}"
        current = self._edit(dream_id, finish)
        if run.status == "canceled":
            raise DreamCanceled()
        if status == "failed" and not current.get("partial_reason"):
            raise RuntimeError(f"整理员运行失败：{run.error}")

    # ── 检查 ──────────────────────────────────────────────────────────────────

    def _read_dir(self, directory: Path) -> tuple[dict[str, WikiPage], dict[str, str]]:
        """读一个目录里的全部页面；返回 (页面, 无法解析的页面及原因)。"""
        pages, broken = {}, {}
        for path in sorted(directory.glob("*.md")):
            try:
                page = WikiPage.from_file(path)
                if page is None or not page.content.strip():
                    raise ValueError("页面为空")
                pages[path.stem] = page
            except (ValueError, OSError) as exc:
                broken[path.stem] = str(exc)
        return pages, broken

    def check(self, dream_id: str) -> dict:
        """检查新库：格式、大小、"已合并"标记、被删页面，并生成新旧对比。会直接修正 pages/。"""
        directory = self._dir(dream_id)
        pages_dir, base_dir = directory / "pages", directory / "base"
        base, _ = self._read_dir(base_dir)
        pages, broken = self._read_dir(pages_dir)
        problems, merged = [], {}

        def restore_or_drop(name: str) -> None:
            """坏掉的页面还原成原库内容；原库没有这一页就去掉。"""
            if (base_dir / f"{name}.md").exists():
                shutil.copy2(base_dir / f"{name}.md", pages_dir / f"{name}.md")
                pages[name] = base[name]
            else:
                (pages_dir / f"{name}.md").unlink(missing_ok=True)
                pages.pop(name, None)

        for name, reason in broken.items():
            problems.append({"level": "error", "page": name, "detail": f"页面无法解析（{reason}），已还原为整理前的内容"})
            restore_or_drop(name)
        # "已合并"标记：沿着合并链找到最终页面，存在才删除原页。
        marked = {name: m.group(1) for name, page in pages.items() if (m := dream_tools.MERGED_PATTERN.match(page.content.strip()))}
        for name, target in marked.items():
            seen = {name}
            while target in marked and target not in seen:
                seen.add(target)
                target = marked[target]
            if target in pages and target not in marked:
                (pages_dir / f"{name}.md").unlink(missing_ok=True)
                merged[name] = target
            else:
                problems.append({"level": "error", "page": name, "detail": f"标记合并到「{target}」，但目标页不存在，已还原为整理前的内容"})
                restore_or_drop(name)
        for name in merged:
            pages.pop(name, None)
        with self.memory._lock:
            deleted = set(self.memory.provenance.read()["deleted_pages"])
        for name in [n for n in pages if n in deleted]:
            (pages_dir / f"{name}.md").unlink(missing_ok=True)
            pages.pop(name)
            problems.append({"level": "warning", "page": name, "detail": "这个页面已被你删除，整理结果里重新出现，已去掉"})
        for name, page in pages.items():
            size = len(page.to_markdown().encode("utf-8"))
            if size > self.settings.dream_page_max_bytes:
                problems.append({"level": "warning", "page": name, "detail": f"页面有 {size // 1024} KB，超过上限"})
            if not page.description.strip():
                problems.append({"level": "warning", "page": name, "detail": "没有摘要"})
            missing = [link for link in dict.fromkeys(page.related + wiki_links(page.content)) if link not in pages]
            if missing:
                problems.append({"level": "warning", "page": name, "detail": f"引用了不存在的页面：{'、'.join(missing)}"})
        return {"added": sorted(set(pages) - set(base)),
                "removed": sorted(set(base) - set(pages) - set(merged)),
                "changed": sorted(name for name in set(pages) & set(base) if not _same_content(pages[name], base[name])),
                "merged": merged, "problems": problems, "page_count": len(pages), "base_page_count": len(base)}

    # ── 查看 ──────────────────────────────────────────────────────────────────

    def steps(self, dream_id: str, agent: str) -> dict:
        """某个 Agent 的过程记录。"""
        if not AGENT_NAME.match(agent):
            raise ValueError("无效的 Agent 名称")
        path = self._dir(dream_id) / "steps" / f"{agent}.json"
        if not path.exists():
            raise FileNotFoundError("还没有这个 Agent 的过程记录")
        return json.loads(path.read_text(encoding="utf-8"))

    def page(self, dream_id: str, name: str) -> dict:
        """新库里的页面，附整理前和当前原库的同名页面，供对比。"""
        from qrclaw.memory.wiki.page import page_path
        directory = self._dir(dream_id)

        def read(path: Path):
            if not path.exists():
                return None
            page = WikiPage.from_file(path, fallback_name=name)
            return None if page is None else {"content": page.content, "description": page.description,
                                              "tags": page.tags, "related": page.related}
        return {"name": name, "new": read(page_path(directory / "pages", name)),
                "before": read(page_path(directory / "base", name)),
                "current": read(self.memory._page_path(name))}

    # ── 切换与放弃 ────────────────────────────────────────────────────────────

    def _ready(self, dream_id: str) -> dict:
        dream = self.get(dream_id)
        if dream["status"] != "completed":
            raise RuntimeError("这次记忆整理还没有完成")
        if dream.get("applied_at"):
            raise RuntimeError("这次记忆整理已经切换过了")
        if dream.get("archived_at"):
            raise RuntimeError("这次记忆整理已经放弃")
        return dream

    def apply_preview(self, dream_id: str) -> dict:
        """切换前检查：整理期间原库新增或修改的页面、被你删除的页面。"""
        dream = self._ready(dream_id)
        with self.memory._lock:
            state = self.memory.provenance.read()
            live = {path.stem: self.memory.get_page(path.stem) for path in self.memory.pages_dir.glob("*.md")}
        base = dream["base_revisions"]
        changed = sorted(name for name, page in live.items()
                         if page is not None and name not in state["deleted_pages"] and base.get(name) != page.revision)
        deleted = sorted(name for name in state["deleted_pages"] if name in base)
        return {"changed_since_start": changed, "deleted_since_start": deleted, "check": dream["check"]}

    def apply(self, dream_id: str, carry_over: bool = True) -> dict:
        """切换到新库：先自动存整库版本，再替换。整理期间原库的改动默认带上（同名以原库为准）。"""
        dream = self._ready(dream_id)
        directory = self._dir(dream_id)
        new_pages, broken = self._read_dir(directory / "pages")
        if broken:
            raise RuntimeError(f"新库里有无法解析的页面：{'、'.join(broken)}")
        base_pages, _ = self._read_dir(directory / "base")
        with self.memory._lock:
            state = self.memory.provenance.read()
            live = {path.stem: self.memory.get_page(path.stem) for path in self.memory.pages_dir.glob("*.md")}
            base_revisions = dream["base_revisions"]
            changed_live = {name for name, page in live.items()
                            if page is not None and base_revisions.get(name) != page.revision}
            final, keep = {}, set()
            for name, page in new_pages.items():
                if name in state["deleted_pages"]:
                    continue
                if carry_over and name in changed_live:
                    keep.add(name)
                    continue
                before = base_pages.get(name)
                unchanged = before is not None and _same_content(before, page)
                if unchanged and live.get(name) is not None:
                    keep.add(name)
                    continue
                # 做梦写出的页面不标注来源：状态为"来源未追溯"，之后日常提取接入新来源时会先把它存为历史基线。
                page.source_ids, page.status, page.applied_batches = [], "legacy", []
                final[name] = page
            if carry_over:
                keep |= {name for name in changed_live if name not in new_pages and name not in state["deleted_pages"]}
            result = self.memory.store_versions.replace_pages(
                final, keep=keep, actor="dream", detail=f"记忆整理 {dream_id[4:19]}",
                backup_actor="dream", backup_reason="记忆整理前自动保存", log=("记忆整理切换", dream_id))
        self._update(dream_id, applied_at=datetime.now().isoformat(),
                     applied={key: result[key] for key in ("restored", "kept", "removed", "requeued")} | {"backup": result["backup"]["id"]})
        return result

    def archive(self, dream_id: str) -> dict:
        """放弃：删除副本和过程记录，只留任务记录。"""
        dream = self.get(dream_id)
        if dream["status"] in ACTIVE:
            raise RuntimeError("记忆整理还在进行，请先取消")
        directory = self._dir(dream_id)
        for name in ("base", "pages", "transcripts", "steps"):
            shutil.rmtree(directory / name, ignore_errors=True)
        return self._update(dream_id, archived_at=datetime.now().isoformat())

    # ── 服务启停 ──────────────────────────────────────────────────────────────

    def recover(self) -> None:
        """服务启动时：上次没跑完的记忆整理标为失败，副本保留。"""
        for dream in self.list(include_archived=True):
            if dream["status"] in ACTIVE:
                self._update(dream["id"], status="failed", error="服务重启中断", ended_at=datetime.now().isoformat())

    def shutdown(self) -> None:
        """服务退出时请求取消正在运行的记忆整理。"""
        for dream_id in list(self._threads):
            self._canceled.add(dream_id)
