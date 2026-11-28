"""记忆整理（做梦）的专用工具：只对分析员、整理员两个角色可见，只能读写本次做梦的副本。

工具通过线程上下文拿到当前做梦目录，模型只能传页面名，传不了路径。
命令形式参考 Claude 官方记忆工具（view / create / str_replace），但刻意不给"删除"和"重命名"：
整理员要删一页只能用 memory_mark_merged 标记"已合并到某页"，真正删除由代码检查后执行。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import functools
import json
from pathlib import Path
import re
import threading

from pydantic import BaseModel, Field

from qrclaw.memory.wiki.index import atomic_write
from qrclaw.memory.wiki.page import WikiPage, page_path
from qrclaw.memory.wiki.search_ranker import rank_documents
from qrclaw.tools.registry import AgentType, register

_local = threading.local()
BOTH = [AgentType.DREAM_ANALYZER, AgentType.DREAM_ORGANIZER]
# 整理员把一页标记为已合并时写入的正文；代码检查时按这个格式识别。
MERGED_PATTERN = re.compile(r"^已合并到 \[\[([^\[\]]+)\]\]")


@dataclass
class DreamToolContext:
    """一个 Agent 运行期间的工具上下文。"""
    pages_dir: Path
    transcript: Path | None = None        # 分析员只能读分配给自己的这份会话记录
    page_max_bytes: int = 102400
    changes: list[dict] = field(default_factory=list)
    # 同一次做梦的分析员共用一把锁，"读页面 → 改 → 写回"不会被另一个分析员插进来。
    lock: threading.Lock = field(default_factory=threading.Lock)


def set_context(context: DreamToolContext | None) -> None:
    """做梦工作流在启动某个 Agent 前设置，结束后清空。"""
    _local.context = context


def _context() -> DreamToolContext:
    context = getattr(_local, "context", None)
    if context is None:
        raise ToolError("做梦工具只能在记忆整理任务里使用")
    return context


class ToolError(Exception):
    """返回给模型的错误说明。"""


def _tool(fn):
    """工具出错时把原因作为结果返回给模型，让它自己调整，而不是中断整个 Agent。"""
    @functools.wraps(fn)
    def wrapper(**kwargs):
        try:
            return fn(**kwargs)
        except (ToolError, ValueError) as exc:
            return f"错误：{exc}"
    return wrapper


def _path(name: str) -> Path:
    return page_path(_context().pages_dir, name)


def _load(name: str) -> WikiPage:
    path = _path(name)
    if not path.exists():
        raise ToolError(f"页面「{name}」不存在，可以先用 memory_list 或 memory_search 查找")
    page = WikiPage.from_markdown(path.read_text(encoding="utf-8"), fallback_name=name)
    if page is None:
        raise ToolError(f"页面「{name}」是空的")
    return page


def _save(page: WikiPage, action: str) -> None:
    context = _context()
    page.updated_at = datetime.now()
    text = page.to_markdown()
    if len(text.encode("utf-8")) > context.page_max_bytes:
        raise ToolError(f"页面超过 {context.page_max_bytes // 1024} KB 上限，请拆成几个更小的页面")
    atomic_write(_path(page.name), text)
    context.changes.append({"action": action, "page": page.name})


def _clean_list(values: list[str] | None) -> list[str]:
    return list(dict.fromkeys(v.strip() for v in values or [] if v and v.strip()))


# ── 参数 ──────────────────────────────────────────────────────────────────────

class NoArgs(BaseModel):
    pass


class ReadArgs(BaseModel):
    name: str = Field(description="页面名称")
    offset: int = Field(default=0, ge=0, description="从第几行开始（从 0 开始）")
    limit: int = Field(default=200, ge=1, le=400, description="最多读几行")


class SearchArgs(BaseModel):
    query: str = Field(min_length=1, description="关键词，按名称、摘要、标签和正文匹配")
    limit: int = Field(default=10, ge=1, le=20)


class CreateArgs(BaseModel):
    name: str = Field(description="页面名称，沿用「项目名 + 主题」的习惯，如「ai_remind 数据同步流程」")
    description: str = Field(description="一句话摘要，50 字以内")
    content: str = Field(min_length=1, description="Markdown 正文；可以用 [[页面名]] 引用其他页面")
    tags: list[str] = Field(default_factory=list, description="1~3 个标签，第一个写项目名")
    related: list[str] = Field(default_factory=list, description="关联页面名称")


class ReplaceArgs(BaseModel):
    name: str = Field(description="页面名称")
    old_str: str = Field(min_length=1, description="要替换的原文，必须在正文里恰好出现一次")
    new_str: str = Field(default="", description="替换成的新文本，留空表示删掉这段")


class MetaArgs(BaseModel):
    name: str = Field(description="页面名称")
    description: str | None = Field(default=None, description="新的摘要；不改就不传")
    tags: list[str] | None = Field(default=None, description="新的完整标签列表；不改就不传")
    related: list[str] | None = Field(default=None, description="新的完整关联列表；不改就不传")


class MergeArgs(BaseModel):
    name: str = Field(description="要并掉的页面")
    target: str = Field(description="内容已经并入的目标页面，必须存在")


class TranscriptArgs(BaseModel):
    offset: int = Field(default=0, ge=0, description="从第几个字符开始")
    limit: int = Field(default=8000, ge=500, le=20000, description="最多读多少字符")


# ── 工具 ──────────────────────────────────────────────────────────────────────

@register(description="列出副本里的全部记忆页面：名称、摘要、标签、关联和正文字数。", args_model=NoArgs, agents=BOTH)
@_tool
def memory_list() -> str:
    items = []
    for path in sorted(_context().pages_dir.glob("*.md")):
        page = WikiPage.from_markdown(path.read_text(encoding="utf-8"), fallback_name=path.stem)
        if page is None:
            continue
        merged = MERGED_PATTERN.match(page.content.strip())
        items.append({"name": page.name, "description": page.description, "tags": page.tags, "related": page.related,
                      "chars": len(page.content), **({"merged_into": merged.group(1)} if merged else {})})
    return json.dumps({"total": len(items), "pages": items}, ensure_ascii=False)


@register(description="按行分页读取一个页面的正文，每行带行号；next_offset 不为空时可以继续读。", args_model=ReadArgs, agents=BOTH)
@_tool
def memory_read(name: str, offset: int = 0, limit: int = 200) -> str:
    page = _load(name)
    lines = page.content.splitlines()
    chunk = lines[offset:offset + limit]
    end = offset + len(chunk)
    return json.dumps({"name": page.name, "description": page.description, "tags": page.tags, "related": page.related,
                       "total_lines": len(lines), "content": "\n".join(f"{offset + i + 1:>5}\t{line}" for i, line in enumerate(chunk)),
                       "next_offset": end if end < len(lines) else None}, ensure_ascii=False)


@register(description="按关键词在副本里找页面，返回名称、摘要和命中片段。", args_model=SearchArgs, agents=BOTH)
@_tool
def memory_search(query: str, limit: int = 10) -> str:
    from qrclaw.memory.wiki.wiki_memory import WikiMemory
    pages = [page for path in sorted(_context().pages_dir.glob("*.md"))
             if (page := WikiPage.from_markdown(path.read_text(encoding="utf-8"), fallback_name=path.stem)) is not None]
    # 和记忆库检索用同一套中英混合 BM25 排序，多个关键词也能找到，按相关度排。
    hits = []
    for entry in rank_documents(query, pages, WikiMemory._page_search_fields, limit=limit):
        page, folded = entry.item, entry.item.content.casefold()
        at = next((i for term in (query, *query.split()) if (i := folded.find(term.casefold())) >= 0), -1)
        snippet = page.content[max(0, at - 60):at + 120] if at >= 0 else page.content[:120]
        hits.append({"name": page.name, "description": page.description, "snippet": snippet})
    return json.dumps({"query": query, "pages": hits}, ensure_ascii=False)


@register(description="新建一个页面。页面已存在时报错，请改用 memory_str_replace 修改。", args_model=CreateArgs, agents=BOTH)
@_tool
def memory_create(name: str, description: str, content: str, tags: list[str] | None = None, related: list[str] | None = None) -> str:
    with _context().lock:
        if _path(name).exists():
            raise ToolError(f"页面「{name}」已存在（可能是另一个分析员刚建的），请用 memory_read 查看后再用 memory_str_replace 修改")
        _save(WikiPage(name=name, content=content.strip(), description=description.strip(),
                       tags=_clean_list(tags), related=_clean_list(related)), "create")
    return f"已新建页面「{name}」。"


@register(description="把页面正文里的一段原文替换成新文本。原文必须恰好出现一次；改之前先用 memory_read 读最新内容。", args_model=ReplaceArgs, agents=BOTH)
@_tool
def memory_str_replace(name: str, old_str: str, new_str: str = "") -> str:
    with _context().lock:
        page = _load(name)
        count = page.content.count(old_str)
        if count == 0:
            raise ToolError("正文里没有找到这段原文，可能已被另一个分析员改过；请先用 memory_read 读最新内容（行号不属于正文）")
        if count > 1:
            raise ToolError(f"这段原文出现了 {count} 次，请多带一些上下文让它唯一")
        page.content = page.content.replace(old_str, new_str, 1).strip()
        if not page.content:
            raise ToolError("替换后正文为空；要并掉整页请用 memory_mark_merged")
        _save(page, "update")
    return f"已修改页面「{name}」。"


@register(description="修改页面的摘要、标签或关联，只改传入的字段。", args_model=MetaArgs, agents=BOTH)
@_tool
def memory_update_meta(name: str, description: str | None = None, tags: list[str] | None = None, related: list[str] | None = None) -> str:
    with _context().lock:
        page = _load(name)
        if description is not None:
            page.description = description.strip()
        if tags is not None:
            page.tags = _clean_list(tags)
        if related is not None:
            page.related = _clean_list(related)
        _save(page, "update_meta")
    return f"已更新页面「{name}」的摘要、标签或关联。"


@register(description="把一页标记为「已合并到目标页」。先确认它的有效内容都已经并进目标页；真正删除由系统检查后执行。",
          args_model=MergeArgs, agents=[AgentType.DREAM_ORGANIZER])
@_tool
def memory_mark_merged(name: str, target: str) -> str:
    if name == target:
        raise ToolError("不能合并到自己")
    with _context().lock:
        page = _load(name)
        if MERGED_PATTERN.match(_load(target).content.strip()):
            raise ToolError(f"目标页「{target}」自己也已被标记合并，请合并到最终页面")
        page.content = f"已合并到 [[{target}]]"
        _save(page, "mark_merged")
    return f"已把「{name}」标记为合并到「{target}」。"


@register(description="分段读取分配给你的那一个会话的完整记录；next_offset 不为空时继续读，直到读完。",
          args_model=TranscriptArgs, agents=[AgentType.DREAM_ANALYZER])
@_tool
def transcript_read(offset: int = 0, limit: int = 8000) -> str:
    transcript = _context().transcript
    if transcript is None or not transcript.exists():
        raise ToolError("没有分配给你的会话记录")
    text = transcript.read_text(encoding="utf-8")
    chunk = text[offset:offset + limit]
    end = offset + len(chunk)
    return json.dumps({"total_chars": len(text), "offset": offset, "content": chunk,
                       "next_offset": end if end < len(text) else None}, ensure_ascii=False)
