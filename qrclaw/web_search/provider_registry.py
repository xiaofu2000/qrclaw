from typing import Dict, Optional, Type
from qrclaw.web_search.types import WebSearchProvider
from qrclaw.web_search.providers.tavily import TavilySearchProvider
from qrclaw.web_search.providers.duckduckgo import DuckDuckGoSearchProvider
from qrclaw.web_search.providers.google import GoogleSearchProvider

_providers: Dict[str, Type[WebSearchProvider]] = {}


def register_provider(provider_cls: Type[WebSearchProvider]):
    """注册一个新的 Search Provider"""
    _providers[provider_cls().id] = provider_cls


def get_provider(provider_id: str) -> Optional[Type[WebSearchProvider]]:
    """根据 ID 获取 Provider"""
    return _providers.get(provider_id)


# 注册所有 Provider；自动选择的先后顺序见 runtime._PRIORITY_ORDER
register_provider(TavilySearchProvider)
register_provider(GoogleSearchProvider)
register_provider(DuckDuckGoSearchProvider)
