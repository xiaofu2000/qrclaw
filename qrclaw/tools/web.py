"""
Web 工具：联网搜索、网页正文抓取、整站爬取。

- SSRF 防护：阻止私有/内网地址 (10.x, 172.16.x, 192.168.x, localhost)
- LLM 内容压缩：大页面自动摘要（>5000 字符触发，>500k 分块后合成），
  通过 qrclaw.llm_service.get_llm_service() 调用当前配置的模型
- 多后端抓取：Firecrawl > Tavily > Exa > Jina 依次降级
- Base64 图片清理：移除干扰 token 的 base64 编码图片

抓取后端的 API Key：FIRECRAWL_API_KEY / TAVILY_API_KEY / EXA_API_KEY（Jina 无需 Key）。
"""

import concurrent.futures
import ipaddress
import os
import re
import socket
from typing import Optional
from urllib.parse import urlparse

import requests
from pydantic import BaseModel, Field

from qrclaw.tools.registry import register
from qrclaw.web_search.runtime import run_web_search, WebSearchError
from qrclaw.logger import get_logger
from qrclaw.llm_service import get_llm_service

logger = get_logger("qrclaw.tools.web")


# ─── LLM 内容压缩配置 ────────────────────────────────────────────────────────

DEFAULT_MIN_LENGTH_FOR_SUMMARIZATION = 5000
MAX_CONTENT_SIZE = 2_000_000  # 2MB 硬上限
CHUNK_THRESHOLD = 500_000     # 500k 以上启用分块
CHUNK_SIZE = 100_000          # 每块 100k 字符
MAX_OUTPUT_SIZE = 5000        # 最终输出上限

_SSRF_BLOCKED_MESSAGE = "SSRF 防护：URL 指向私有/内网地址，已被阻止"


# ─── SSRF 防护 ──────────────────────────────────────────────────────────────

# 已知内部 hostname 黑名单
_BLOCKED_HOSTNAMES = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "169.254.169.254",  # AWS/GCP 元数据端点
    "metadata.aws.internal",
})

# CGNAT 范围 (RFC 6598)
_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")


def _is_blocked_ip(ip_str: str) -> bool:
    """
    检查 IP 是否为私有/内网地址：RFC 1918 私有地址、Loopback、Link-local、
    Reserved、Multicast/Unspecified、CGNAT (100.64.0.0/10)。

    注意：不阻止 198.18.x.x（Benchmark 网络），该范围常被 DNS 污染使用，
    公共网站可能被错误解析到这里，阻止它会误杀正常网站。
    """
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
        or ip.is_multicast or ip.is_unspecified or ip in _CGNAT_NETWORK
    )


def _is_safe_url(url: str) -> bool:
    """
    检查 URL 是否安全（阻止 SSRF 攻击）：hostname 非空、不在内部黑名单、
    DNS 可解析且解析结果都不是私有/内网地址。

    198.18.x.x (Benchmark 网络) 可能因 DNS 污染出现，此时发出警告但不阻止。
    """
    try:
        hostname = (urlparse(url).hostname or "").strip().lower()
        if not hostname or hostname in _BLOCKED_HOSTNAMES:
            return False

        try:
            addr_info = socket.getaddrinfo(hostname, None, socket.AF_UNSPEC, socket.SOCK_STREAM)
        except socket.gaierror:
            # DNS 解析失败，安全起见阻止
            return False

        for _family, _, _, _, sockaddr in addr_info:
            ip_str = sockaddr[0]
            if ip_str.startswith("198.18."):
                logger.warning(f"SSRF 注意：{hostname} 解析到 Benchmark 地址 {ip_str}（可能是 DNS 污染）")
                continue
            if _is_blocked_ip(ip_str):
                return False
        return True

    except Exception as exc:
        logger.warning(f"SSRF 防护：URL 安全检查异常 {url}: {exc}")
        return False


def _with_scheme(url: str) -> str:
    """没有协议头的 URL 默认补 https://。"""
    return url if url.startswith(("http://", "https://")) else f"https://{url}"


# ─── Base64 图片清理 ────────────────────────────────────────────────────────

def _clean_base64_images(text: str) -> str:
    """
    移除 base64 编码图片，减少 token 占用。

    匹配格式：
    - (data:image/png;base64,...) 带括号
    - data:image/[type];base64,... 不带括号
    """
    text = re.sub(r'\(data:image/[^;]+;base64,[A-Za-z0-9+/=]+\)', '[图片已移除]', text)
    return re.sub(r'data:image/[^;]+;base64,[A-Za-z0-9+/=]+', '[图片已移除]', text)


# ─── LLM 内容压缩 ────────────────────────────────────────────────────────────

def _call_llm_sync(system_prompt: str, user_prompt: str) -> Optional[str]:
    """同步调用当前配置的 LLM 处理内容，失败返回 None。"""
    try:
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        response = get_llm_service().chat(messages, temperature=0.1)
        return response.content if response else None
    except Exception as e:
        logger.warning(f"LLM 调用失败: {e}")
        return None


def _truncate_summary(text: str) -> str:
    """摘要强制截断到输出上限。"""
    if len(text) > MAX_OUTPUT_SIZE:
        return text[:MAX_OUTPUT_SIZE] + "\n\n[... 摘要已截断 ...]"
    return text


def _process_content_with_llm(
    content: str,
    url: str = "",
    title: str = "",
    min_length: int = DEFAULT_MIN_LENGTH_FOR_SUMMARIZATION,
) -> Optional[str]:
    """
    使用 LLM 处理网页内容，生成压缩摘要。

    处理策略：
    - < 5000 字符：返回 None（调用方保留原文）
    - 5000 - 500k 字符：单次 LLM 摘要
    - > 500k 字符：分块处理后合成
    - > 2MB：拒绝处理，返回提示
    """
    content_len = len(content)

    # 硬上限：超过 2MB 拒绝处理
    if content_len > MAX_CONTENT_SIZE:
        size_mb = content_len / 1_000_000
        logger.warning(f"内容过大 ({size_mb:.1f}MB > 2MB)，拒绝处理")
        return f"[内容过大无法处理: {size_mb:.1f}MB。请使用更具体的 URL 或搜索更聚焦的来源。]"

    # 内容太短，跳过处理
    if content_len < min_length:
        return None

    context_parts = []
    if title:
        context_parts.append(f"标题: {title}")
    if url:
        context_parts.append(f"来源: {url}")
    context_str = "\n".join(context_parts) + "\n\n" if context_parts else ""

    if content_len > CHUNK_THRESHOLD:
        logger.info(f"内容较大 ({content_len} 字符)，使用分块处理...")
        return _process_large_content_chunked(content, context_str)

    return _summarize_content(content, context_str)


def _summarize_content(content: str, context_str: str) -> Optional[str]:
    """对内容进行 LLM 摘要"""
    system_prompt = """你是一个网页内容分析专家。你的任务是为网页内容创建一个全面但简洁的摘要。

要求：
1. 保留所有关键信息（事实、数据、见解、可操作信息）
2. 使用 markdown 格式，包含标题、列表、引用等
3. 保留重要的引用、代码片段、具体细节
4. 输出应该易于扫描和理解

目标是保留所有重要信息的同时大幅减少长度。"""

    user_prompt = f"""请处理以下网页内容并创建 markdown 摘要：

{context_str}内容：
{content}

创建摘要，保留所有关键信息和重要细节。"""

    result = _call_llm_sync(system_prompt, user_prompt)

    if result:
        result = _truncate_summary(result)
        original_len = len(content)
        final_len = len(result)
        ratio = (final_len / original_len * 100) if original_len > 0 else 100
        logger.info(f"内容压缩: {original_len} -> {final_len} 字符 ({ratio:.1f}%)")

    return result


def _process_large_content_chunked(content: str, context_str: str) -> str:
    """
    处理超大内容：分块 -> 并行摘要 -> 合成。

    策略：
    1. 将内容分成 100k 字符的块
    2. 每个块单独调用 LLM 获取摘要
    3. 将所有摘要合并后再次调用 LLM 合成
    """
    chunks = [content[i:i + CHUNK_SIZE] for i in range(0, len(content), CHUNK_SIZE)]
    total = len(chunks)
    logger.info(f"分块处理：拆分为 {total} 个块，每块 ~{CHUNK_SIZE} 字符")

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(total, 4)) as executor:
        summaries = list(executor.map(
            lambda item: _summarize_chunk(item[1], context_str, f"[第 {item[0] + 1}/{total} 部分]"),
            enumerate(chunks),
        ))

    valid_summaries = [f"## 第 {idx + 1} 部分\n{summary}" for idx, summary in enumerate(summaries) if summary]

    if not valid_summaries:
        logger.warning("所有块处理均失败，回退到原文截断")
        return content[:MAX_OUTPUT_SIZE] + f"\n\n[内容过长，已截断前 {MAX_OUTPUT_SIZE} 字符]"

    logger.info(f"成功处理 {len(valid_summaries)}/{total} 个块")

    # 单块成功，直接返回
    if len(valid_summaries) == 1:
        return valid_summaries[0]

    return _synthesize_summaries(valid_summaries, context_str)


def _summarize_chunk(chunk: str, context_str: str, chunk_info: str) -> Optional[str]:
    """对单个块进行摘要（在线程池中运行），失败返回 None。"""
    system_prompt = """你是文档分块处理专家。你的任务是从大文档的【单个部分】提取关键信息。

重要原则：
1. 不要写引言或结论（这是部分内容）
2. 专注于提取所有关键事实、数据、见解
3. 保留原始格式的重要引用、代码片段
4. 使用结构化格式便于后续合成
5. 不要提及"如上所述"、"见下文"等跨节引用"""

    user_prompt = f"""从以下文档的【部分内容】中提取关键信息：

{context_str}{chunk_info}

内容：
{chunk}

提取所有重要信息，使用结构化格式。"""

    result = _call_llm_sync(system_prompt, user_prompt)
    if result:
        logger.debug(f"块摘要完成: {len(chunk)} -> {len(result)} 字符")

    return result


def _synthesize_summaries(summaries: list, context_str: str) -> str:
    """将多个块摘要合成为最终摘要"""
    combined = "\n\n---\n\n".join(summaries)

    system_prompt = """你是内容合成专家。你的任务是将多个部分摘要合成为一个连贯、完整的最终摘要。

要求：
1. 移除重复信息
2. 保留所有关键事实、数据、可操作信息
3. 保持清晰的结构
4. 总长度控制在合理范围内（< 5000 字符）

输出应该是一个完整、连贯的摘要，而非松散的部分集合。"""

    user_prompt = f"""将以下各部分摘要合成为一个完整摘要：

{context_str}各部分摘要：
{combined}

创建统一、结构化的最终摘要。"""

    result = _call_llm_sync(system_prompt, user_prompt)

    if not result:
        # 合成失败，回退到拼接
        logger.warning("摘要合成失败，回退到拼接")
        fallback = "\n\n".join(summaries)
        if len(fallback) > MAX_OUTPUT_SIZE:
            fallback = fallback[:MAX_OUTPUT_SIZE] + "\n\n[已截断...]"
        return fallback

    return _truncate_summary(result)


# ─── 多后端获取 ──────────────────────────────────────────────────────────────

def _api_key(name: str) -> str:
    """读取抓取后端的 API Key：Tavily 来自 QRClaw 配置（含环境变量覆盖），其他后端只认环境变量。"""
    if name == "TAVILY_API_KEY":
        from qrclaw.config import TAVILY_API_KEY
        return (TAVILY_API_KEY or "").strip()
    return os.getenv(name, "").strip()


def _has_api_key(name: str) -> bool:
    """检查后端 API Key 是否已配置"""
    return bool(_api_key(name))


def _firecrawl_client():
    """按环境变量创建 Firecrawl 客户端（FIRECRAWL_API_URL 可指向自建服务）。"""
    from firecrawl import Firecrawl
    kwargs = {"api_key": os.getenv("FIRECRAWL_API_KEY")}
    api_url = os.getenv("FIRECRAWL_API_URL", "").strip()
    if api_url:
        kwargs["api_url"] = api_url
    return Firecrawl(**kwargs)


def _tavily_post(endpoint: str, payload: dict, timeout: int) -> requests.Response:
    """调用 Tavily 的 extract / crawl 接口。"""
    return requests.post(
        f"https://api.tavily.com/{endpoint}",
        json={**payload, "api_key": _api_key("TAVILY_API_KEY")},
        timeout=timeout,
    )


def _multi_backend_fetch_sync(url: str) -> str:
    """同步多后端获取网页正文，优先级：Firecrawl > Tavily > Exa > Jina。"""
    # 先补协议头再检查：没有协议头时 urlparse 取不到 hostname，会被误判为不安全。
    url = _with_scheme(url)
    if not _is_safe_url(url):
        return f"[{_SSRF_BLOCKED_MESSAGE}]"

    # Firecrawl
    if _has_api_key("FIRECRAWL_API_KEY"):
        try:
            result = _firecrawl_client().scrape(url=url, formats=["markdown"])
            content = ""
            if result and hasattr(result, "markdown"):
                content = result.markdown or ""
            elif isinstance(result, dict):
                content = result.get("markdown", "") or ""
            if content:
                logger.info(f"Firecrawl 获取成功: {url}")
                return content
        except Exception as e:
            logger.debug(f"Firecrawl 获取失败: {e}")

    # Tavily
    if _has_api_key("TAVILY_API_KEY"):
        try:
            resp = _tavily_post("extract", {"urls": [url]}, timeout=60)
            if resp.status_code == 200:
                results = resp.json().get("results", [])
                content = (results[0].get("raw_content") or results[0].get("content", "")) if results else ""
                if content:
                    logger.info(f"Tavily 获取成功: {url}")
                    return content
        except Exception as e:
            logger.debug(f"Tavily 获取失败: {e}")

    # Exa
    if _has_api_key("EXA_API_KEY"):
        try:
            from exa_py import Exa
            result = Exa(api_key=os.getenv("EXA_API_KEY")).get_contents([url], text=True)
            content = ""
            if result and hasattr(result, "results") and result.results:
                content = result.results[0].text or ""
            if content:
                logger.info(f"Exa 获取成功: {url}")
                return content
        except Exception as e:
            logger.debug(f"Exa 获取失败: {e}")

    # Jina（最终降级）
    try:
        content = _fetch_with_jina_sync(url)
        if content:
            logger.info(f"Jina 获取成功: {url}")
            return content
    except Exception as e:
        logger.debug(f"Jina 获取失败: {e}")

    return "[无法获取网页内容，所有后端均失败]"


def _fetch_with_jina_sync(url: str) -> str:
    """同步 Jina AI Reader 获取（无需 Key）"""
    response = requests.get(
        f"https://r.jina.ai/{url}",
        headers={"Accept": "application/json", "X-Return-Format": "markdown"},
        timeout=30,
    )
    if response.status_code != 200:
        return response.text
    try:
        data = response.json()
        content = data.get("data", {}).get("content", "")
        if not content:
            content = data.get("data", {}).get("text", "正文为空")
        return content
    except Exception:
        return response.text


# ─── 参数模型 ────────────────────────────────────────────────────────────────

class WebSearchArgs(BaseModel):
    query: str = Field(description="搜索关键词，用自然语言描述想查找的内容")
    max_results: int = Field(default=5, description="最大结果数")


class WebExtractArgs(BaseModel):
    urls: list = Field(description="要抓取的网页 URL 列表，最多5个，例如 ['https://example.com']")
    use_compression: bool = Field(default=True, description="是否使用 LLM 压缩大页面内容")


class WebCrawlArgs(BaseModel):
    url: str = Field(description="要爬取的站点根 URL，例如 https://docs.example.com")
    instructions: str = Field(default="", description="爬取指令，描述要提取的内容（可选）")
    max_pages: int = Field(default=10, description="最大爬取页面数（默认10，最大20）")
    use_compression: bool = Field(default=True, description="是否使用 LLM 压缩每个页面内容")


# ─── 工具函数 ────────────────────────────────────────────────────────────────


@register(description="联网搜索，获取最新信息，适合查找新闻、文档、技术资料", args_model=WebSearchArgs)
def web_search(query: str, max_results: int = 5) -> str:
    """执行 Web 搜索，自动选择可用的 Provider（例如 Tavily），结果格式化为 Markdown。"""
    logger.debug(f"联网搜索: {query}")
    try:
        response = run_web_search(query=query, max_results=max_results)

        lines = [f"### 搜索结果 (Provider: {response.provider})"]
        if response.answer:
            lines.append(f"\n**AI 摘要:**\n{response.answer}\n")

        if not response.results:
            return "未找到相关结果"

        for i, r in enumerate(response.results, 1):
            lines.append(f"{i}. [{r.title}]({r.url})")
            snippet = _clean_base64_images(r.snippet).replace("\n", " ").strip()
            if len(snippet) > 200:
                snippet = snippet[:200] + "..."
            lines.append(f"   > {snippet}\n")

        logger.info(f"搜索成功: {query}, 找到 {response.count} 条结果")
        return "\n".join(lines)

    except WebSearchError as e:
        error_msg = f"搜索配置错误: {e}"
        logger.warning(error_msg)
        return error_msg
    except Exception as e:
        logger.error(f"搜索失败: {query}, 错误: {e}", exc_info=True)
        return f"搜索执行失败: {e}"


@register(
    description=(
        "访问指定网页并提取纯净的 Markdown 正文。支持批量 URL（最多5个），并发抓取后逐个返回。\n"
        "特性：SSRF 防护、多后端 fallback（Firecrawl > Tavily > Exa > Jina）、LLM 内容压缩、Base64 图片清理。"
    ),
    args_model=WebExtractArgs,
)
def web_extract(urls: list, use_compression: bool = True) -> str:
    """批量抓取网页正文，并发处理多个 URL。"""
    if not urls:
        return "错误：urls 不能为空"

    # 限制最多5个
    urls = [u for u in urls if isinstance(u, str)][:5]
    logger.debug(f"批量抓取: {urls}")

    def _fetch_one(url: str) -> dict:
        try:
            full_url = _with_scheme(url)
            if not _is_safe_url(full_url):
                return {"url": url, "error": _SSRF_BLOCKED_MESSAGE, "content": ""}

            url = full_url
            content = _multi_backend_fetch_sync(url)
            if not content or content.startswith("[无法获取"):
                return {"url": url, "error": content, "content": ""}

            content = _clean_base64_images(content)
            if use_compression:
                content = _process_content_with_llm(content, url) or content

            logger.info(f"抓取成功: {url}, 长度: {len(content)}")
            return {"url": url, "content": content, "error": None}

        except Exception as e:
            logger.error(f"抓取失败: {url}, 错误: {e}", exc_info=True)
            return {"url": url, "error": str(e), "content": ""}

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(urls), 5)) as executor:
        results = list(executor.map(_fetch_one, urls))

    # 单个 URL 直接返回内容，多个返回结构化结果
    if len(results) == 1:
        r = results[0]
        return r["error"] or r["content"]

    lines = []
    for r in results:
        lines.append(f"## {r['url']}")
        lines.append(f"错误：{r['error']}" if r["error"] else r["content"])
        lines.append("")
    return "\n".join(lines)


def _crawl_with_firecrawl(url: str, max_pages: int, pages: list[dict]) -> None:
    """Firecrawl 整站爬取，结果追加到 pages；兼容不同 SDK 版本的返回格式。"""
    logger.info(f"Firecrawl 爬取: {url}, limit={max_pages}")
    crawl_result = _firecrawl_client().crawl(
        url=url,
        limit=max_pages,
        scrape_options={"formats": ["markdown"]},
    )

    data_list = []
    if hasattr(crawl_result, "data"):
        data_list = crawl_result.data or []
    elif isinstance(crawl_result, dict):
        data_list = crawl_result.get("data", [])
    elif isinstance(crawl_result, list):
        data_list = crawl_result

    for item in data_list:
        if isinstance(item, dict):
            pages.append({
                "url": item.get("url", item.get("metadata", {}).get("sourceURL", "")),
                "title": item.get("title", item.get("metadata", {}).get("title", "")),
                "content": item.get("markdown", item.get("content", "")),
            })
        elif hasattr(item, "markdown"):
            meta = getattr(item, "metadata", {}) or {}
            pages.append({
                "url": getattr(item, "url", meta.get("sourceURL", "")),
                "title": meta.get("title", ""),
                "content": item.markdown or "",
            })
    logger.info(f"Firecrawl 爬取完成: {len(pages)} 页")


def _crawl_with_tavily(url: str, instructions: str, max_pages: int, pages: list[dict]) -> None:
    """Tavily 整站爬取（Firecrawl 不可用时降级），结果追加到 pages。"""
    payload: dict = {"url": url, "limit": max_pages}
    if instructions:
        payload["instructions"] = instructions
    resp = _tavily_post("crawl", payload, timeout=120)
    if resp.status_code != 200:
        logger.warning(f"Tavily crawl 返回 {resp.status_code}")
        return
    for item in resp.json().get("results", []):
        pages.append({
            "url": item.get("url", ""),
            "title": item.get("title", ""),
            "content": item.get("raw_content") or item.get("content", ""),
        })
    logger.info(f"Tavily 爬取完成: {len(pages)} 页")


@register(
    description=(
        "爬取整个网站或文档站的多个页面，一次调用获取站点全貌。\n"
        "适合场景：读取文档站所有章节、爬取某模块下的全部页面、重构前了解整个代码库文档。\n"
        "后端：优先 Firecrawl，降级 Tavily。需要 FIRECRAWL_API_KEY 或 TAVILY_API_KEY。"
    ),
    args_model=WebCrawlArgs,
)
def web_crawl(url: str, instructions: str = "", max_pages: int = 10, use_compression: bool = True) -> str:
    """爬取站点多个页面，并发 LLM 压缩后返回结构化结果。"""
    logger.debug(f"爬取站点: {url}, max_pages={max_pages}")

    # 先补协议头再检查：没有协议头时 urlparse 取不到 hostname，会被误判为不安全。
    url = _with_scheme(url)
    if not _is_safe_url(url):
        return f"[{_SSRF_BLOCKED_MESSAGE}]"
    max_pages = min(max_pages, 20)
    pages: list[dict] = []

    if _has_api_key("FIRECRAWL_API_KEY"):
        try:
            _crawl_with_firecrawl(url, max_pages, pages)
        except Exception as e:
            logger.warning(f"Firecrawl 爬取失败: {e}，尝试 Tavily")

    if not pages and _has_api_key("TAVILY_API_KEY"):
        try:
            _crawl_with_tavily(url, instructions, max_pages, pages)
        except Exception as e:
            logger.warning(f"Tavily 爬取失败: {e}")

    if not pages:
        return (
            "错误：爬取失败，所有后端均不可用。\n"
            "需要 FIRECRAWL_API_KEY 或 TAVILY_API_KEY。\n"
            "也可改用 web_extract 逐页抓取。"
        )

    # ── 并发 LLM 压缩 ────────────────────────────────────────────────────────
    if use_compression:
        def _compress_page(page: dict) -> dict:
            content = page.get("content", "")
            if not content:
                return page
            content = _clean_base64_images(content)
            page["content"] = _process_content_with_llm(content, page.get("url", ""), page.get("title", "")) or content
            return page

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(pages), 4)) as executor:
            pages = list(executor.map(_compress_page, pages))
    else:
        for page in pages:
            page["content"] = _clean_base64_images(page.get("content", ""))

    # ── 格式化输出 ────────────────────────────────────────────────────────────
    lines = [f"# 爬取结果：{url}（共 {len(pages)} 页）\n"]
    for i, page in enumerate(pages, 1):
        title = page.get("title") or page.get("url", f"第 {i} 页")
        lines.append(f"## {i}. {title}")
        lines.append(f"URL: {page.get('url', '')}\n")
        lines.append(page.get("content", "") or "（无内容）")
        lines.append("")

    result = "\n".join(lines)
    logger.info(f"web_crawl 完成: {url}, {len(pages)} 页, {len(result)} 字符")
    return result
