"""记忆页面的版本历史：每次修改留一个不可变版本并记下改动者，可查看、回滚，也能抹除内容。

参照 Claude Managed Agents 的记忆版本：
- 每次写入（新建、更新、状态变化、删除、回滚）都记一条版本，删除页面后历史仍保留；
- 保留 30 天，且每页至少保留最近若干个版本，当前版本永远保留；
- 聊天来源被撤销时，抹除引用它的版本正文，只留下"谁在什么时候改过"的记录。

目录：memory/.history/<页面名哈希>/index.json 记录版本列表，r<版本号>.md 是该版本的完整页面。
调用方必须持有 WikiMemory 的锁。
"""
from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path

from qrclaw.memory.wiki.index import atomic_write
from qrclaw.memory.wiki.page import WikiPage

# 改动者：界面按这些值显示中文名称。
ACTORS = ("extraction", "explicit", "repair", "user", "agent", "restore", "dream", "system", "unknown")
OPERATIONS = ("create", "update", "status", "delete", "restore", "import")


class WikiHistory:
    """单个工作空间的页面版本历史。"""

    def __init__(self, memory, *, keep: int | None = None, days: int | None = None):
        from qrclaw.config import settings
        self.memory = memory
        self.root = memory.memory_dir / ".history"
        self.keep = settings.memory.history_keep if keep is None else keep
        self.days = settings.memory.history_days if days is None else days

    # ── 路径 ──────────────────────────────────────────────────────────────────

    def _dir(self, name: str) -> Path:
        """页面名先按页面规则校验，再用哈希作目录名，避免 "." 等特殊名称越出目录。"""
        self.memory._page_path(name)
        return self.root / hashlib.sha256(name.encode("utf-8")).hexdigest()[:24]

    def _read(self, name: str) -> dict:
        path = self._dir(name) / "index.json"
        if not path.exists():
            return {"name": name, "versions": []}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("name") != name or not isinstance(data.get("versions"), list):
                raise ValueError(name)
            return data
        except (ValueError, TypeError) as exc:
            raise ValueError(f"页面「{name}」的版本记录损坏") from exc

    def _write(self, data: dict) -> None:
        directory = self._dir(data["name"])
        directory.mkdir(parents=True, exist_ok=True)
        atomic_write(directory / "index.json", json.dumps(data, ensure_ascii=False, indent=2))

    # ── 写入 ──────────────────────────────────────────────────────────────────

    def record(self, page: WikiPage, *, operation: str, actor: str, detail: str = "",
               state: dict | None = None, previous: WikiPage | None = None) -> dict:
        """记下 page 这个版本。previous 是被覆盖的旧页面：它若早于版本功能、还没有记录，先补一条。"""
        if operation not in OPERATIONS or actor not in ACTORS:
            raise ValueError(f"无效的版本记录：{operation} / {actor}")
        data = self._read(page.name)
        if previous is not None and not any(v["revision"] == previous.revision for v in data["versions"]):
            data["versions"].append(self._entry(previous, "import", "unknown", "", state, store=True))
        data["versions"] = [v for v in data["versions"] if not (v["revision"] == page.revision and v["operation"] != "delete")]
        entry = self._entry(page, operation, actor, detail, state, store=True)
        data["versions"].append(entry)
        self._prune(data)
        self._write(data)
        return entry

    def record_delete(self, page: WikiPage, *, actor: str, detail: str = "", state: dict | None = None) -> dict:
        """删除只记一条没有正文的记录；被删页面的最后一个版本仍保留，可以恢复。"""
        if actor not in ACTORS:
            raise ValueError(f"无效的改动者：{actor}")
        data = self._read(page.name)
        if not any(v["revision"] == page.revision for v in data["versions"]):
            data["versions"].append(self._entry(page, "import", "unknown", "", state, store=True))
        entry = self._entry(page, "delete", actor, detail, state, store=False)
        data["versions"].append(entry)
        self._prune(data)
        self._write(data)
        return entry

    def _entry(self, page: WikiPage, operation: str, actor: str, detail: str, state: dict | None, *, store: bool) -> dict:
        sources = (state or {}).get("sources", {})
        sessions = list(dict.fromkeys(s["session_id"] for key in page.source_ids
                                      if (s := sources.get(key)) and s.get("session_id")))
        if store:
            directory = self._dir(page.name)
            directory.mkdir(parents=True, exist_ok=True)
            atomic_write(directory / f"r{page.revision}.md", page.to_markdown())
        return {"revision": page.revision, "operation": operation, "actor": actor, "detail": detail,
                "at": datetime.now().isoformat(), "description": page.description, "status": page.status,
                "source_ids": list(page.source_ids), "sessions": sessions,
                "has_content": store, "redacted": False}

    def _prune(self, data: dict) -> None:
        """超过保留期且不在最近 keep 个之内的版本删除；最新的一条永远保留。"""
        versions = data["versions"]
        cutoff = datetime.now() - timedelta(days=self.days)
        recent = {id(v) for v in versions[-max(1, self.keep):]}
        kept = [v for v in versions if id(v) in recent or datetime.fromisoformat(v["at"]) >= cutoff]
        live = {v["revision"] for v in kept if v["has_content"]}
        directory = self._dir(data["name"])
        for version in versions:
            if version not in kept and version["has_content"] and version["revision"] not in live:
                (directory / f"r{version['revision']}.md").unlink(missing_ok=True)
        data["versions"] = kept

    # ── 读取 ──────────────────────────────────────────────────────────────────

    def list(self, name: str) -> list[dict]:
        """新的在前。"""
        return list(reversed(self._read(name)["versions"]))

    def get(self, name: str, revision: int) -> tuple[dict, WikiPage | None]:
        """返回版本记录和当时的页面；正文已抹除或不存在时页面为 None。"""
        versions = [v for v in self._read(name)["versions"] if v["revision"] == revision]
        if not versions:
            raise FileNotFoundError("没有这个版本")
        entry = next((v for v in reversed(versions) if v["has_content"]), versions[-1])
        if not entry["has_content"]:
            return entry, None
        path = self._dir(name) / f"r{revision}.md"
        if not path.exists():
            return entry, None
        return entry, WikiPage.from_markdown(path.read_text(encoding="utf-8"), fallback_name=name)

    def removed_pages(self) -> list[dict]:
        """有历史但已不在记忆库里的页面，供"恢复已删除的记忆"使用。"""
        result = []
        if not self.root.exists():
            return result
        for path in sorted(self.root.glob("*/index.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                name = data["name"]
                if self.memory.page_exists(name):
                    continue
                restorable = [v for v in data["versions"] if v["has_content"]]
                if not restorable:
                    continue
                last = data["versions"][-1]
                result.append({"name": name, "removed_at": last["at"], "removed_by": last["actor"],
                               "revision": restorable[-1]["revision"], "description": restorable[-1].get("description", "")})
            except (ValueError, KeyError, TypeError, OSError):
                continue
        return sorted(result, key=lambda item: item["removed_at"], reverse=True)

    # ── 抹除 ──────────────────────────────────────────────────────────────────

    def redact_sources(self, source_ids: set[str]) -> int:
        """聊天来源撤销后，抹掉引用它的版本正文，只保留改动记录。返回抹除的版本数。"""
        if not source_ids or not self.root.exists():
            return 0
        count = 0
        for path in self.root.glob("*/index.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            changed = False
            for version in data.get("versions", []):
                if version.get("has_content") and source_ids.intersection(version.get("source_ids", [])):
                    (path.parent / f"r{version['revision']}.md").unlink(missing_ok=True)
                    version.update(has_content=False, redacted=True, description="")
                    changed = True
                    count += 1
            if changed:
                # 同一版本号可能被多条记录共用正文文件；删掉后其余记录也不能再声称有正文。
                gone = {v["revision"] for v in data["versions"] if v.get("redacted")}
                for version in data["versions"]:
                    if version["revision"] in gone and version.get("has_content"):
                        version.update(has_content=False, redacted=True, description="")
                atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2))
        return count
