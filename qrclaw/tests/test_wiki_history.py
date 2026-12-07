"""记忆版本：单页历史与改动者、回滚、恢复已删除页面、来源撤销后抹除、整库版本与整体退回。"""
from datetime import datetime, timedelta
import json
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from qrclaw.memory.wiki import WikiMemory
from qrclaw.memory.wiki.extraction import ExtractionRunner
from qrclaw.memory.wiki.extraction.config import ExtractionConfig
from qrclaw.memory.wiki.extraction.schemas import ConsolidatePageSchema, ExtractionSchema, WikiPageSchema
from qrclaw.memory.wiki.history import WikiHistory
from qrclaw.memory.wiki.index import atomic_write
from qrclaw.server.app import create_app
from qrclaw.workspace import Workspace


@pytest.fixture
def wiki(tmp_path, monkeypatch):
    """禁止真实计时器和外部模型。"""
    memory = WikiMemory.for_workspace(tmp_path / "memory")
    worker = memory.repair_worker
    monkeypatch.setattr(worker, "resume", lambda: None)
    worker.config = ExtractionConfig(idle_seconds=0, cooldown_seconds=0)
    worker.runner.llm_analyzer = MagicMock()
    worker.runner.llm_analyzer.consolidate.return_value = ConsolidatePageSchema(content="按剩余来源重建", tags=[], related=[])
    yield memory
    worker.close()


def tracked(wiki, name="偏好", body="喜欢中文", session="会话", message="u1"):
    sources = wiki.provenance.capture([{"uuid": message, "role": "user", "content": body}], session)
    return wiki.save_page(name, body, description="用户偏好", source_ids=[s["id"] for s in sources]), sources


def ops(wiki, name):
    return [(v["operation"], v["actor"]) for v in reversed(wiki.history.list(name))]


def test_every_write_is_versioned_with_actor_and_session(wiki):
    page, sources = tracked(wiki)
    wiki.save_page(page.name, "喜欢中文，回答简洁", description="用户偏好", expected_page=page,
                   source_ids=page.source_ids, actor="user", detail="手动修改")
    latest = wiki.history.list(page.name)[0]
    assert ops(wiki, page.name) == [("create", "system"), ("update", "user")]
    assert latest["detail"] == "手动修改" and latest["sessions"] == ["会话"]
    entry, old = wiki.history.get(page.name, page.revision)
    assert old.content == "喜欢中文" and entry["has_content"]


def test_pages_written_before_versioning_are_imported_on_first_change(wiki):
    """启用版本前就存在的页面，第一次被覆盖时先补记原内容。"""
    path = wiki.pages_dir / "旧笔记.md"
    path.write_text("没有元数据的旧格式正文", encoding="utf-8")
    old = wiki.get_page("旧笔记")
    wiki.save_page("旧笔记", "新正文", expected_page=old)
    assert ops(wiki, "旧笔记") == [("import", "unknown"), ("update", "system")]
    assert wiki.history.get("旧笔记", old.revision)[1].content == "没有元数据的旧格式正文"


def test_extraction_explicit_and_repair_record_their_own_actor(wiki):
    sources = wiki.provenance.capture([{"uuid": "u1", "role": "user", "content": "以后用中文"}], "会话")
    runner = ExtractionRunner(wiki, llm_analyzer=MagicMock())
    runner.llm_analyzer.consolidate.return_value = ConsolidatePageSchema(content="以后用中文，代码注释也用中文")
    create = ExtractionSchema(needs_update=True, pages=[WikiPageSchema(action="create", name="语言", content="以后用中文", source_ids=[sources[0]["id"]])])
    assert runner.process_extraction_result(create, sources=sources) == 1
    more = wiki.provenance.capture([{"uuid": "u2", "role": "user", "content": "注释也用中文"}], "会话")
    append = ExtractionSchema(needs_update=True, pages=[WikiPageSchema(action="append", name="语言", content="注释也用中文", source_ids=[more[-1]["id"]])])
    assert runner.process_extraction_result(append, sources=more, explicit=True) == 1
    wiki.provenance.invalidate("会话", {"u2"})
    assert wiki.repair_worker.process_due(force=True) == 1
    assert ops(wiki, "语言") == [("create", "extraction"), ("update", "explicit"), ("status", "system"), ("update", "repair")]


def test_deleted_page_keeps_history_and_can_be_restored(wiki):
    page, _ = tracked(wiki)
    wiki.delete_page(page.name, actor="agent", detail="Agent 调用删除工具")
    assert wiki.history.removed_pages()[0] | {"removed_at": None} == {
        "name": page.name, "removed_at": None, "removed_by": "agent", "revision": page.revision, "description": "用户偏好"}
    restored = wiki.provenance.restore_version(page.name, page.revision, None)
    assert restored.content == "喜欢中文" and restored.revision > page.revision
    assert page.name not in wiki.provenance.read()["deleted_pages"]
    assert wiki.retrievable(restored)
    source = wiki.provenance.read()["sources"][restored.source_ids[0]]
    assert source["kind"] == "manual"
    assert ops(wiki, page.name)[-2:] == [("delete", "agent"), ("restore", "restore")]
    assert wiki.history.removed_pages() == []


def test_restore_live_page_checks_current_revision(wiki):
    page, _ = tracked(wiki)
    edited = wiki.provenance.manual_edit(page.name, page.revision, "改坏了", "", [], [])
    with pytest.raises(RuntimeError):
        wiki.provenance.restore_version(page.name, page.revision, page.revision)
    with pytest.raises(ValueError):
        wiki.provenance.restore_version(page.name, edited.revision, edited.revision)
    restored = wiki.provenance.restore_version(page.name, page.revision, edited.revision)
    assert (restored.content, restored.description) == ("喜欢中文", "用户偏好")
    assert wiki.history.list(page.name)[0]["detail"] == f"恢复到版本 {page.revision}"


def test_withdrawn_chat_source_is_redacted_from_page_and_store_history(wiki):
    """删掉的聊天必须彻底消失：历史版本和整库快照里的正文都被抹除，改动记录保留。"""
    page, _ = tracked(wiki, body="旧邮箱 old@example.test")
    version = wiki.store_versions.create(reason="测试")
    other, _ = tracked(wiki, name="其他", body="不相关", session="另一个会话")
    wiki.provenance.invalidate("会话", {"u1"})
    for entry in wiki.history.list(page.name):
        assert entry["redacted"] and not entry["has_content"]
    assert wiki.history.list(other.name)[0]["has_content"]
    files = " ".join(p.read_text(encoding="utf-8") for p in wiki.history.root.rglob("*.md"))
    assert "old@example.test" not in files
    with pytest.raises(FileNotFoundError, match="抹除"):
        wiki.provenance.restore_version(page.name, page.revision, None)
    summary = next(v for v in wiki.store_versions.list() if v["id"] == version["id"])
    assert summary["redacted"] == [page.name] and page.name not in summary["pages"]
    assert not list((wiki.store_versions.root / version["id"] / "pages").glob("*.md"))


def test_history_prune_keeps_recent_versions_and_head(wiki):
    """30 天内的版本全部保留；更早的只保留最近 keep 个，当前版本永远保留。"""
    history = WikiHistory(wiki, keep=2, days=30)
    wiki.history = history
    page = wiki.save_page("笔记", "第 0 版")
    for i in range(1, 5):
        page = wiki.save_page("笔记", f"第 {i} 版", expected_page=page)
    assert len(history.list("笔记")) == 5
    data = history._read("笔记")
    for version in data["versions"]:
        version["at"] = (datetime.now() - timedelta(days=31)).isoformat()
    history._write(data)
    page = wiki.save_page("笔记", "第 5 版", expected_page=page)
    assert [v["revision"] for v in history.list("笔记")] == [page.revision, page.revision - 1]
    assert len(list(history._dir("笔记").glob("r*.md"))) == 2
    history.keep = 1
    data = history._read("笔记")
    for version in data["versions"]:
        version["at"] = (datetime.now() - timedelta(days=31)).isoformat()
    history._write(data)
    page = wiki.save_page("笔记", "第 6 版", expected_page=page)
    assert [v["revision"] for v in history.list("笔记")] == [page.revision]


def test_history_directory_names_cannot_escape(wiki):
    for name in ("..", "."):
        assert wiki.history._dir(name).parent == wiki.history.root
    with pytest.raises(ValueError):
        wiki.history.list("../越界")


def test_store_restore_replaces_pages_without_tombstones(wiki):
    keep, _ = tracked(wiki, name="保留", body="保留的内容", message="k")
    changed, _ = tracked(wiki, name="会被改", body="原始内容", message="c")
    wiki.provenance.baseline(wiki.get_page("保留"))
    version = wiki.store_versions.create(reason="整理前")
    later, _ = tracked(wiki, name="之后新增", body="新内容", message="n")
    current = wiki.provenance.manual_edit("会被改", changed.revision, "改过的内容", "", [], [])
    result = wiki.store_versions.restore(version["id"])
    assert result["restored"] == ["会被改", "保留"] and result["removed"] == ["之后新增"]
    assert result["backup"]["pages"] == ["之后新增", "会被改", "保留"]
    restored = wiki.get_page("会被改")
    assert restored.content == "原始内容" and restored.revision > current.revision
    assert not wiki.page_exists("之后新增")
    state = wiki.provenance.read()
    assert "之后新增" not in state["deleted_pages"]
    assert [entry["name"] for entry in json.loads((wiki.memory_dir / "index.json").read_text())["pages"]] == ["会被改", "保留"]
    assert ops(wiki, "之后新增")[-1] == ("delete", "restore")
    # 退回本身也能撤销：退回前的备份可以再退回去。
    wiki.store_versions.restore(result["backup"]["id"])
    assert wiki.get_page("会被改").content == "改过的内容" and wiki.page_exists("之后新增")


def test_store_restore_requeues_pages_whose_sources_were_withdrawn(wiki):
    page, _ = tracked(wiki)
    version = wiki.store_versions.create()
    meta_path = wiki.store_versions.root / version["id"] / "meta.json"
    # 模拟快照写入后来源才失效、但快照未被抹除的情况（例如旧版本留下的快照）。
    meta = json.loads(meta_path.read_text())
    wiki.provenance.invalidate("会话", {"u1"})
    atomic_write(meta_path, json.dumps(meta, ensure_ascii=False))
    (wiki.store_versions.root / version["id"] / "pages").mkdir(exist_ok=True)
    (wiki.store_versions.root / version["id"] / "pages" / f"{page.name}.md").write_text(page.to_markdown(), encoding="utf-8")
    result = wiki.store_versions.restore(version["id"])
    assert result["requeued"] == [page.name]
    assert not wiki.retrievable(wiki.get_page(page.name))
    assert wiki.provenance.read()["repairs"][page.name]["status"] == "pending"


def test_store_versions_are_pruned_and_ids_validated(wiki):
    wiki.store_versions.keep = 2
    ids = [wiki.store_versions.create(reason=str(i))["id"] for i in range(3)]
    for version_id in ids:
        meta_path = wiki.store_versions.root / version_id / "meta.json"
        meta = json.loads(meta_path.read_text())
        meta["created_at"] = (datetime.now() - timedelta(days=40)).isoformat()
        meta_path.write_text(json.dumps(meta))
    newest = wiki.store_versions.create(reason="最新")["id"]
    assert len(wiki.store_versions.list()) == 2 and wiki.store_versions.list()[0]["id"] == newest
    with pytest.raises(ValueError):
        wiki.store_versions.restore("../pages")


def test_history_and_store_version_api(wiki, tmp_path):
    page, _ = tracked(wiki)
    workspace = Workspace(_root=tmp_path)
    with TestClient(create_app(workspace), base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
        edited = client.patch(f"/v1/wiki/pages/{page.name}", json={"revision": page.revision, "content": "改坏了",
                                                                     "description": "", "tags": [], "related": []}).json()
        history = client.get(f"/v1/wiki/pages/{page.name}/history").json()
        assert history["exists"] and [i["actor"] for i in history["items"]] == ["user", "system"]
        old = client.get(f"/v1/wiki/pages/{page.name}/history/{page.revision}").json()
        assert old["content"] == "喜欢中文"
        assert client.get(f"/v1/wiki/pages/{page.name}/history/999").status_code == 404
        stale = client.post(f"/v1/wiki/pages/{page.name}/restore", json={"revision": page.revision, "current_revision": page.revision})
        assert stale.status_code == 409
        restored = client.post(f"/v1/wiki/pages/{page.name}/restore", json={"revision": page.revision, "current_revision": edited["revision"]})
        assert restored.status_code == 200 and restored.json()["content"] == "喜欢中文"

        created = client.post("/v1/wiki/store-versions", json={"reason": "试一下"}).json()
        assert created["reason"] == "试一下" and created["pages"] == [page.name]
        assert client.get("/v1/wiki/store-versions").json()["items"][0]["id"] == created["id"]
        current = client.get(f"/v1/wiki/pages/{page.name}").json()
        assert client.delete(f"/v1/wiki/pages/{page.name}?revision={current['revision']}").json() == {"deleted": True}
        assert client.get("/v1/wiki/removed").json()["items"][0]["name"] == page.name
        assert client.get(f"/v1/wiki/pages/{page.name}/history").json()["exists"] is False
        back = client.post(f"/v1/wiki/store-versions/{created['id']}/restore").json()
        assert back["restored"] == [page.name]
        assert client.get(f"/v1/wiki/pages/{page.name}").json()["content"] == "喜欢中文"
        assert client.post("/v1/wiki/store-versions/sv_20990101_000000_abcdef/restore").status_code == 404
        assert client.post("/v1/wiki/store-versions/bad/restore").status_code == 400


def test_store_restore_reconfirms_manual_sources_voided_by_page_deletion(wiki):
    """删页会作废这页的手动来源；整库退回把它带回来时要重新登记确认，不能变成"来源已撤销"。"""
    page, _ = tracked(wiki)
    edited = wiki.provenance.manual_edit(page.name, page.revision, "我确认过的正文", "我的摘要", [], [])
    version = wiki.store_versions.create()
    wiki.delete_page(page.name)
    voided = edited.source_ids[0]
    assert wiki.provenance.read()["sources"][voided]["state"] == "withdrawn"
    result = wiki.store_versions.restore(version["id"])
    assert result["requeued"] == []
    restored = wiki.get_page(page.name)
    assert restored.content == "我确认过的正文" and restored.status == "ready" and wiki.retrievable(restored)
    sources = wiki.provenance.read()["sources"]
    assert voided not in restored.source_ids
    assert [sources[key]["kind"] for key in restored.source_ids] == ["manual"]
    assert wiki.provenance.read()["repairs"].get(page.name) is None
