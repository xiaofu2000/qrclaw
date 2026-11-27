"""工作空间级 Wiki 管理、单页版本、整库版本与记忆做梦接口，沿用本地服务的访问控制。"""
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from .wiki_service import WikiService


class EditWikiPageRequest(BaseModel):
    """提交完整页面字段及读取时的版本，防止后台任务覆盖用户草稿。"""
    revision: int = Field(ge=0, strict=True)
    content: str = Field(min_length=1, max_length=500000)
    description: str = Field(default="", max_length=1000)
    tags: list[str] = Field(default_factory=list, max_length=100)
    related: list[str] = Field(default_factory=list, max_length=100)


class RestoreVersionRequest(BaseModel):
    """恢复到历史版本；current_revision 是界面看到的当前版本，已删除页面传 null。"""
    revision: int = Field(ge=0, strict=True)
    current_revision: int | None = Field(default=None, ge=0, strict=True)


class StoreVersionRequest(BaseModel):
    """手动保存整库版本时可附一句说明。"""
    reason: str = Field(default="", max_length=200)


class StartDreamRequest(BaseModel):
    """发起记忆整理；session_ids 省略时用默认勾选的会话。"""
    session_ids: list[str] | None = Field(default=None, max_length=100)
    instructions: str = Field(default="", max_length=4000)


class ApplyDreamRequest(BaseModel):
    """切换到新库；carry_over 表示带上整理期间原库的改动。"""
    carry_over: bool = True


def build_wiki_router(workspace) -> APIRouter:
    """接口目录由启动工作空间确定，客户端只能传入受校验的页面或任务标识。"""
    router = APIRouter(prefix="/v1/wiki")
    service = WikiService(workspace.memory_dir)

    @router.get("/pages")
    def list_pages(q: str = Query(default="", max_length=500), offset: int = Query(default=0, ge=0), limit: int = Query(default=20, ge=1, le=100)):
        """返回管理页所需的分页摘要。"""
        return service.list_pages(q, offset, limit)

    @router.get("/status")
    def status():
        """查询进度不会启动或重复提交后台任务。"""
        return service.status()

    @router.post("/lint")
    def lint():
        """Web 检查只运行确定性规则，语义检查通过用户明确要求 Agent 执行。"""
        return service.lint()

    @router.get("/pages/{name}")
    def get_page(name: str):
        """读取正文、来源和版本，已删除页面返回 404。"""
        try:
            return service.get_page(name)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.patch("/pages/{name}")
    def edit_page(name: str, request: EditWikiPageRequest):
        """用户确认的新正文独立保存为来源，版本不符时拒绝覆盖。"""
        service.wiki._page_path(name)
        for related in request.related:
            service.wiki._page_path(related)
        tags = list(dict.fromkeys(tag.strip() for tag in request.tags if tag.strip()))
        try:
            page = service.wiki.provenance.manual_edit(name, request.revision, request.content,
                                                      request.description, tags, request.related)
            return service.wiki.provenance.detail(page)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.delete("/pages/{name}")
    def delete_page(name: str, revision: int = Query(ge=0)):
        """删除前确认页面版本，取消整理且禁止旧结果将页面恢复。"""
        service.wiki._page_path(name)
        with service.wiki._lock:
            page = service.wiki.get_page(name)
            if not page:
                raise HTTPException(status_code=404, detail="记忆页面不存在")
            if page.revision != revision:
                raise HTTPException(status_code=409, detail="记忆已更新，请重新载入后删除")
            service.wiki.delete_page(name)
        return {"deleted": True}

    @router.post("/pages/{name}/repair")
    def repair(name: str):
        """将页面加入整理队列，遵守自动整理的闲置和冷却策略。"""
        service.wiki._page_path(name)
        try:
            service.wiki.provenance.queue(name)
            return service.get_page(name)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.get("/pages/{name}/history")
    def page_history(name: str):
        """页面的全部版本，新的在前；已删除的页面也能查。"""
        return service.history(name)

    @router.get("/pages/{name}/history/{revision}")
    def page_version(name: str, revision: int):
        """某个历史版本的正文；正文被抹除时只返回改动记录。"""
        try:
            return service.version(name, revision)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/pages/{name}/restore")
    def restore_page(name: str, request: RestoreVersionRequest):
        """恢复成历史版本，按你确认的整页修改保存。"""
        service.wiki._page_path(name)
        try:
            page = service.wiki.provenance.restore_version(name, request.revision, request.current_revision)
            return service.wiki.provenance.detail(page)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/removed")
    def removed_pages():
        """已不在记忆库、但还能从历史恢复的页面。"""
        return {"items": service.wiki.history.removed_pages()}

    @router.get("/store-versions")
    def store_versions():
        """整库版本，新的在前。"""
        return {"items": service.wiki.store_versions.list()}

    @router.post("/store-versions")
    def create_store_version(request: StoreVersionRequest):
        """把当前整个记忆库保存成一个版本。"""
        return service.wiki.store_versions.create(actor="user", reason=request.reason.strip() or "手动保存")

    @router.post("/store-versions/{version_id}/restore")
    def restore_store_version(version_id: str):
        """整库退回到这个版本；退回前会自动保存当前库。"""
        try:
            return service.wiki.store_versions.restore(version_id, actor="restore")
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    # ── 记忆整理（做梦）──────────────────────────────────────────────────────

    dreams = service.wiki.dreams

    def dream_call(action):
        """统一把找不到映射为 404、状态冲突映射为 409；参数错误由全局处理为 400。"""
        try:
            return action()
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/dreams/candidates")
    def dream_candidates():
        """候选会话及默认勾选。"""
        return {"items": dreams.candidates()}

    @router.post("/dreams")
    def start_dream(request: StartDreamRequest):
        """发起一次记忆整理，后台运行。"""
        return dream_call(lambda: dreams.start(request.session_ids, request.instructions))

    @router.get("/dreams")
    def list_dreams(include_archived: bool = False):
        """记忆整理列表，新的在前。"""
        return {"items": dreams.list(include_archived)}

    @router.get("/dreams/{dream_id}")
    def get_dream(dream_id: str):
        """详情：阶段、每个会话的进度、检查结果、用量。"""
        return dream_call(lambda: dreams.get(dream_id))

    @router.get("/dreams/{dream_id}/steps/{agent}")
    def dream_steps(dream_id: str, agent: str):
        """某个 Agent 的过程记录（analyzer-01、organizer 等）。"""
        return dream_call(lambda: dreams.steps(dream_id, agent))

    @router.get("/dreams/{dream_id}/pages/{name}")
    def dream_page(dream_id: str, name: str):
        """新库里的页面，附整理前和当前原库的同名页面。"""
        return dream_call(lambda: dreams.page(dream_id, name))

    @router.post("/dreams/{dream_id}/cancel")
    def cancel_dream(dream_id: str):
        """取消；正在跑的 Agent 在下一步开始前停下。"""
        return dream_call(lambda: dreams.cancel(dream_id))

    @router.get("/dreams/{dream_id}/apply-preview")
    def dream_apply_preview(dream_id: str):
        """切换前检查：整理期间原库的改动、被你删除的页面。"""
        return dream_call(lambda: dreams.apply_preview(dream_id))

    @router.post("/dreams/{dream_id}/apply")
    def apply_dream(dream_id: str, request: ApplyDreamRequest):
        """切换到新库；切换前自动保存整库版本，可在"版本与恢复"里退回。"""
        return dream_call(lambda: dreams.apply(dream_id, request.carry_over))

    @router.post("/dreams/{dream_id}/archive")
    def archive_dream(dream_id: str):
        """放弃：删除副本和过程记录。"""
        return dream_call(lambda: dreams.archive(dream_id))

    return router
