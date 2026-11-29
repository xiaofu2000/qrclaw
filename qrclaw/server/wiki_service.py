"""Web 与 Agent 共用的 Wiki 查询、编辑、版本、做梦和检查业务逻辑。"""
from pathlib import Path


from qrclaw.memory.wiki import WikiMemory
from qrclaw.memory.wiki.lint import lint_report
from qrclaw.memory.wiki.extraction.indexer import ExtractionIndexer
from qrclaw.memory.wiki.page import page_path


class WikiService:
    """所有接口限制在指定工作空间，读写复用同一个 Wiki 管理器。"""

    def __init__(self, memory_dir: Path):
        """接收服务启动时确定的目录，不接受客户端传递文件路径。"""
        self.wiki = WikiMemory.for_workspace(memory_dir)

    def _check_name(self, name: str) -> None:
        """页面名不合法或越出页面目录时抛 ValueError（接口返回 400）。"""
        page_path(self.wiki.pages_dir, name)

    def list_pages(self, query: str = "", offset: int = 0, limit: int = 20) -> dict:
        """管理页面可以找到待整理记忆；返回摘要，不传输所有正文和来源原文。"""
        with self.wiki._lock:
            pages = self.wiki.list_pages(include_unavailable=True)
            if query.strip():
                terms = query.casefold().split()
                pages = [p for p in pages if all(t in " ".join([p.name, p.description, p.content, *p.tags]).casefold() for t in terms)]
            pages.sort(key=lambda p: (p.updated_at.isoformat(), p.name), reverse=True)
            jobs = self.wiki.provenance.read_readonly()["repairs"]
            items = []
            for page in pages[offset:offset + limit]:
                item = page.to_index_entry()
                job = jobs.get(page.name, {})
                if job.get("status") in ("pending", "processing", "failed"):
                    item["status"] = job["status"]
                items.append(item)
            return {"items": items, "total": len(pages), "offset": offset, "limit": limit}

    def get_page(self, name: str) -> dict:
        """详情在同一短锁内读取页面和来源，避免混用不同版本。"""
        self._check_name(name)
        with self.wiki._lock:
            if name in self.wiki.provenance.read_readonly()["deleted_pages"]:
                raise FileNotFoundError("记忆页面不存在")
            page = self.wiki.get_page(name)
            if page is None:
                raise FileNotFoundError("记忆页面不存在")
            return self.wiki.provenance.detail(page)

    def edit_page(self, name: str, revision: int, content: str, description: str,
                  tags: list[str], related: list[str]) -> dict:
        """用户确认的新正文独立保存为来源；版本不符时抛 RuntimeError，页面不存在时抛 FileNotFoundError。"""
        self._check_name(name)
        for item in related:
            self._check_name(item)
        tags = list(dict.fromkeys(tag.strip() for tag in tags if tag.strip()))
        page = self.wiki.provenance.manual_edit(name, revision, content, description, tags, related)
        return self.wiki.provenance.detail(page)

    def delete_page(self, name: str, revision: int) -> dict:
        """删除前确认页面版本；页面不存在抛 FileNotFoundError，版本已变抛 RuntimeError。"""
        self._check_name(name)
        with self.wiki._lock:
            page = self.wiki.get_page(name)
            if not page:
                raise FileNotFoundError("记忆页面不存在")
            if page.revision != revision:
                raise RuntimeError("记忆已更新，请重新载入后删除")
            self.wiki.delete_page(name)
        return {"deleted": True}

    def queue_repair(self, name: str) -> dict:
        """把页面加入整理队列并返回最新详情。"""
        self._check_name(name)
        self.wiki.provenance.queue(name)
        return self.get_page(name)

    def restore_version(self, name: str, revision: int, current_revision: int | None) -> dict:
        """恢复成历史版本，按用户确认的整页修改保存。"""
        self._check_name(name)
        page = self.wiki.provenance.restore_version(name, revision, current_revision)
        return self.wiki.provenance.detail(page)

    def history(self, name: str) -> dict:
        """页面版本列表；不返回正文，查看某个版本时再单独读取。"""
        with self.wiki._lock:
            items = self.wiki.history.list(name)
            return {"name": name, "exists": self.wiki.page_exists(name) and name not in self.wiki.provenance.read()["deleted_pages"],
                    "items": items}

    def version(self, name: str, revision: int) -> dict:
        """某个版本的完整页面；正文被抹除时 content 为 null。"""
        with self.wiki._lock:
            entry, page = self.wiki.history.get(name, revision)
        result = dict(entry, name=name, content=None, tags=[], related=[])
        if page is not None:
            result.update(content=page.content, description=page.description, tags=page.tags, related=page.related)
        return result

    def status(self) -> dict:
        """汇总工作空间整理队列、会话提取进度和正在进行的记忆整理，不返回待处理正文。"""
        with self.wiki._lock:
            jobs = list(self.wiki.provenance.read_readonly()["repairs"].values())
            repairs = [{k: j.get(k) for k in ("name", "status", "reason", "queued_at", "last_attempt", "error", "finished_at")} for j in jobs]
        extractions = []
        for path in sorted((self.wiki.memory_dir / ".extractions").glob("*.json")):
            try:
                if not path.resolve().is_relative_to(path.parent.resolve()):
                    raise ValueError("进度路径超出工作空间")
                state = ExtractionIndexer(self.wiki.memory_dir, path.stem).get_state()
                extractions.append({"session_id": path.stem, "pending_count": len(state.pending_messages),
                    "last_attempt": state.last_attempt_time, "last_completed": state.last_extraction_time,
                    "total_extractions": state.total_extractions, "status": state.extraction_status,
                    "error": state.last_error})
            except (ValueError, OSError):
                extractions.append({"session_id": path.stem, "error": "提取进度无法读取"})
        pending = sum(j["status"] in ("pending", "processing", "failed") for j in repairs) + sum(bool(e.get("pending_count")) for e in extractions)
        dream = self.wiki.dreams.active()
        return {"pending": pending + (1 if dream else 0), "repairs": repairs, "extractions": extractions, "dream": dream}

    def lint(self, semantic: bool = False) -> dict:
        """规则检查无需模型；只有用户请求的语义检查才调用 LLM。"""
        return lint_report(self.wiki, semantic)
