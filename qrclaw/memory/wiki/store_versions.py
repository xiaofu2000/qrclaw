"""整库版本：把整个记忆库存成一份快照，需要时整体退回。

参照 Claude Managed Agents 做梦的做法：整理结果不直接改原库，切换前原库要能整体保留和退回。
目录：memory/.store-versions/<版本 ID>/ 下有 pages/（快照时的全部页面）和 meta.json。
来源撤销时，快照里引用该来源的页面会被删除，并记在 meta.json 的 redacted 里。
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import shutil
import uuid

from qrclaw.logger import get_logger
from qrclaw.memory.wiki.index import atomic_write
from qrclaw.memory.wiki.page import WikiPage

logger = get_logger("qrclaw.memory.wiki.store_versions")
VERSION_ID = re.compile(r"^sv_\d{8}_\d{6}_[0-9a-f]{6}$")


class WikiStoreVersions:
    """单个工作空间的整库版本。"""

    def __init__(self, memory, *, keep: int | None = None, days: int | None = None):
        from qrclaw.config import settings
        self.memory = memory
        self.root = memory.memory_dir / ".store-versions"
        self.keep = settings.memory.store_versions_keep if keep is None else keep
        self.days = settings.memory.store_versions_days if days is None else days

    def _dir(self, version_id: str) -> Path:
        if not isinstance(version_id, str) or not VERSION_ID.match(version_id):
            raise ValueError("无效的版本 ID")
        return self.root / version_id

    def _meta(self, version_id: str) -> dict:
        path = self._dir(version_id) / "meta.json"
        if not path.exists():
            raise FileNotFoundError("没有这个整库版本")
        return json.loads(path.read_text(encoding="utf-8"))

    # ── 保存 ──────────────────────────────────────────────────────────────────

    def create(self, *, actor: str = "user", reason: str = "") -> dict:
        """复制当前全部页面；连同历史基线一起保存，退回后来源修复仍能找到旧基线。"""
        with self.memory._lock:
            state = self.memory.provenance.read()
            version_id = f"sv_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"
            directory = self._dir(version_id)
            pages_dir = directory / "pages"
            pages_dir.mkdir(parents=True)
            pages = {}
            for path in sorted(self.memory.pages_dir.glob("*.md")):
                page = self.memory.get_page(path.stem)
                if page is None or path.stem in state["deleted_pages"]:
                    continue
                shutil.copy2(path, pages_dir / path.name)
                pages[page.name] = {"revision": page.revision, "source_ids": page.source_ids, "description": page.description}
            meta = {"id": version_id, "created_at": datetime.now().isoformat(), "actor": actor, "reason": reason,
                    "page_count": len(pages), "pages": pages,
                    "baselines": {name: state["baselines"][name] for name in pages if name in state["baselines"]},
                    "redacted": []}
            atomic_write(directory / "meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
            self.memory.index.append_log("保存整库版本", version_id, f"{len(pages)} 个页面；{reason}")
            self._prune(keep_id=version_id)
            return self._summary(meta)

    def _prune(self, keep_id: str) -> None:
        """超过保留期且不在最近 keep 份之内的版本删除。"""
        versions = self._all()
        cutoff = datetime.now() - timedelta(days=self.days)
        recent = {meta["id"] for meta in versions[:max(1, self.keep)]}
        for meta in versions:
            if meta["id"] in recent or meta["id"] == keep_id or datetime.fromisoformat(meta["created_at"]) >= cutoff:
                continue
            shutil.rmtree(self._dir(meta["id"]), ignore_errors=True)

    # ── 读取 ──────────────────────────────────────────────────────────────────

    def _all(self) -> list[dict]:
        if not self.root.exists():
            return []
        result = []
        for path in self.root.glob("sv_*/meta.json"):
            try:
                result.append(json.loads(path.read_text(encoding="utf-8")))
            except (ValueError, OSError):
                logger.warning("整库版本记录损坏，已跳过：%s", path.parent.name)
        return sorted(result, key=lambda meta: meta["created_at"], reverse=True)

    @staticmethod
    def _summary(meta: dict) -> dict:
        return {key: meta[key] for key in ("id", "created_at", "actor", "reason", "page_count")} | {
            "pages": sorted(meta["pages"]), "redacted": meta.get("redacted", [])}

    def list(self) -> list[dict]:
        """新的在前。"""
        return [self._summary(meta) for meta in self._all()]

    # ── 退回 ──────────────────────────────────────────────────────────────────

    def restore(self, version_id: str, *, actor: str = "restore") -> dict:
        """整库退回到指定版本：先自动保存当前库，再替换全部页面。

        - 退回的页面版本号一律递增，正在进行的提取或修复会因版本不符而失败，稍后基于新内容重试；
        - 当前库里多出来的页面移除但不写删除标记，之后的新对话仍能重新建立它们；
        - 退回的页面若引用了已失效的来源，标为等待整理，交给来源修复。
        """
        meta = self._meta(version_id)
        with self.memory._lock:
            # 同一把锁内先备份再替换，备份和替换之间不会混入其他写入。
            backup = self.create(actor="system", reason=f"退回到 {meta['created_at'][:16].replace('T', ' ')} 的版本前自动保存")
            state = self.memory.provenance.read()
            source_dir = self._dir(version_id) / "pages"
            restored: dict[str, WikiPage] = {}
            for path in sorted(source_dir.glob("*.md")):
                page = WikiPage.from_markdown(path.read_text(encoding="utf-8"), fallback_name=path.stem)
                if page is not None:
                    restored[page.name] = page
            current = {path.stem: self.memory.get_page(path.stem) for path in self.memory.pages_dir.glob("*.md")}
            when = meta["created_at"][:16].replace("T", " ")
            detail = f"整库退回到 {when} 的版本"
            for name, page in current.items():
                if name in restored or page is None:
                    continue
                state["page_revisions"][name] = max(page.revision, state["page_revisions"].get(name, 0))
                self.memory.history.record_delete(page, actor=actor, detail=detail, state=state)
                self.memory._page_path(name).unlink(missing_ok=True)
                state["repairs"].pop(name, None)
                state["baselines"].pop(name, None)
            requeue = []
            for name, page in restored.items():
                previous = current.get(name)
                page.revision = max(previous.revision if previous else 0, state["page_revisions"].get(name, 0), page.revision) + 1
                page.updated_at = datetime.now()
                invalid = [key for key in page.source_ids if state["sources"].get(key, {}).get("state") != "valid"]
                if any(state["sources"].get(key, {}).get("kind") != "manual" for key in invalid):
                    # 聊天来源被撤销：不能直接带回旧正文，交给来源修复按剩余有效来源重建。
                    page.status = "pending"
                    requeue.append(name)
                elif invalid:
                    # 只是你确认过的手动来源因删页被作废：退回是你的明确操作，按确认内容重新登记。
                    confirmed = self.memory.provenance.add_manual_source(state, name, previous, page.content,
                                                                         page.description, page.tags, page.related)
                    page.source_ids = [key for key in page.source_ids if key not in invalid] + [confirmed]
                    page.status = "ready"
                elif page.status in ("pending", "processing", "failed"):
                    page.status = "ready" if page.source_ids else "legacy"
                atomic_write(self.memory._page_path(name), page.to_markdown())
                self.memory.history.record(page, operation="restore", actor=actor, detail=detail, state=state, previous=previous)
                state["deleted_pages"].pop(name, None)
                state["repairs"].pop(name, None)
                if name in meta.get("baselines", {}):
                    state["baselines"][name] = meta["baselines"][name]
                else:
                    state["baselines"].pop(name, None)
            for name in requeue:
                self.memory.provenance._queue(state, name, "整库退回后来源已失效")
            self.memory.provenance.write(state)
            self.memory.index.rebuild_from_pages_dir()
            self.memory.index.append_log("整库退回", version_id, f"恢复 {len(restored)} 个页面；退回前已保存为 {backup['id']}")
        self.memory.invalidate_cache()
        if requeue:
            self.memory.repair_worker.resume()
        return {"restored": sorted(restored), "removed": sorted(set(current) - set(restored)),
                "backup": backup, "requeued": requeue}

    # ── 抹除 ──────────────────────────────────────────────────────────────────

    def redact_sources(self, source_ids: set[str]) -> int:
        """调用方持锁。快照里引用已撤销来源的页面整页删除，记在 redacted 里。"""
        if not source_ids:
            return 0
        count = 0
        for meta in self._all():
            names = [name for name, info in meta["pages"].items() if source_ids.intersection(info.get("source_ids", []))]
            if not names:
                continue
            directory = self._dir(meta["id"])
            for name in names:
                (directory / "pages" / f"{name}.md").unlink(missing_ok=True)
                meta["pages"].pop(name)
                meta.get("baselines", {}).pop(name, None)
                meta.setdefault("redacted", []).append(name)
                count += 1
            meta["page_count"] = len(meta["pages"])
            atomic_write(directory / "meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
        return count
