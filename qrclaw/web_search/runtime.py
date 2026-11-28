from typing import Optional
from qrclaw.web_search.types import WebSearchResponse
from qrclaw.web_search.provider_registry import get_provider
from qrclaw.logger import get_logger

logger = get_logger("qrclaw.web_search.runtime")

# 自动选择时的尝试顺序：Tavily（最强，需要 Key）> Google（需要 Key）> DuckDuckGo（免费保底）
_PRIORITY_ORDER = ["tavily", "google", "duckduckgo"]


class WebSearchError(Exception):
    """Web Search Runtime Error"""
    pass


def run_web_search(query: str, max_results: int = 5, provider_id: Optional[str] = None, **kwargs) -> WebSearchResponse:
    """
    执行 Web 搜索：指定 provider_id 时只用它，否则按优先级依次尝试可用的 Provider，
    某个 Provider 出错时自动换下一个。
    """
    provider_ids = [provider_id] if provider_id else list(_PRIORITY_ORDER)

    tried: list[str] = []
    last_error: Exception | None = None

    for pid in provider_ids:
        provider_cls = get_provider(pid)
        if not provider_cls:
            continue

        provider = provider_cls()
        if not provider.is_available():
            continue

        tried.append(provider.id)
        logger.info(f"Executing web search with provider: {provider.name}")

        try:
            return provider.search(query=query, max_results=max_results, **kwargs)
        except Exception as e:
            last_error = e
            logger.error(f"Web search failed with {provider.name}: {e}")
            continue

    fallback_error = f"No web search provider succeeded. Tried: {tried or provider_ids}"
    if last_error:
        raise WebSearchError(f"{fallback_error}; last error: {last_error}") from last_error
    raise WebSearchError(fallback_error)
