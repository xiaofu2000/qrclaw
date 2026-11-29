"""
LiteLLM Provider

统一 LLM 调用接口，支持 100+ 提供商（OpenAI/Vertex/Azure/Anthropic/DeepSeek 等）。
通过 LiteLLM 库实现，无需关注底层差异。

配置项（优先级从高到低）：
1. LITELLM_API_KEY / LITELLM_MODEL / LITELLM_BASE_URL（推荐）

"""
import litellm
from typing import Callable
from litellm import completion
from litellm.exceptions import RateLimitError, ServiceUnavailableError, APIError, APIConnectionError
from urllib.parse import urlparse

from qrclaw.cancellation import TaskCancelledError, check_cancelled, interruptible_sleep
from qrclaw.providers.base import LLMProvider, LLMResponse, ToolCall
from qrclaw.config import (
    LITELLM_API_KEY,
    LITELLM_MODEL,
    LITELLM_BASE_URL,
    LITELLM_API_BASE,
    LITELLM_PROXY_URL,
)
from qrclaw.logger import get_logger

logger = get_logger("qrclaw.providers.litellm")

# Provider 前缀映射表（根据 base_url 自动推断）
PROVIDER_PREFIX_MAP = {
    "api.openai.com": "openai",
    "api minimaxi.com": "minimax",
    "api.minimaxi.com": "minimax",
    "api.deepseek.com": "deepseek",
    "api.anthropic.com": "anthropic",
    "generativelanguage.googleapis.com": "vertex_ai",
    "azure.com": "azure",
    "api.cohere.com": "cohere",
    "api.mistral.ai": "mistral",
    "api.huggingface.co": "huggingface",
    "openrouter.ai": "openrouter",
}
def _infer_provider(model: str, base_url: str | None) -> str:
    """
    推断模型对应的 provider 前缀。

    LiteLLM 要求模型格式为 provider/model-name，如 minimax/MiniMax-M2.7-highspeed
    如果模型名已包含 /，说明已有前缀，直接返回原值。
    """
    if "/" in model:
        return model  # 已有前缀

    if not base_url:
        return model  # 无法推断，返回原值

    # 从 base_url 提取 host
    parsed = urlparse(base_url if base_url.startswith("http") else f"https://{base_url}")
    host = parsed.netloc.lower()

    # 查找匹配的 provider
    for pattern, provider in PROVIDER_PREFIX_MAP.items():
        if pattern in host:
            logger.debug(f"从 base_url 推断 provider: {base_url} -> {provider}")
            return f"{provider}/{model}"

    return model  # 无法推断，返回原值
class LiteLLMProvider(LLMProvider):
    """
    LiteLLM 统一调用接口。

    支持的模型格式：
    - openai/gpt-4o
    - anthropic/claude-3-sonnet
    - vertex_ai/gemini-pro
    - deepseek/deepseek-chat
    - minimax/MiniMax-M2.7-highspeed
    - 详见 https://docs.litellm.ai/docs/providers
    """

    def __init__(self):
        self._configure(LITELLM_API_KEY, LITELLM_MODEL, LITELLM_BASE_URL, LITELLM_API_BASE, LITELLM_PROXY_URL)

        # LiteLLM 全局开关（模块级副作用，不是死代码）
        litellm.drop_params = True  # 忽略不支持的参数
        litellm.set_verbose = False

        logger.info(f"LiteLLM 渠道已初始化: model={self._model}")

    def _configure(self, api_key, model: str, base_url, api_base, proxy_url) -> None:
        """保存连接参数；base_url 优先于 api_base，并按地址自动推断 provider 前缀。"""
        self._api_key = api_key
        self._base_url = base_url or api_base or None
        self._proxy_url = proxy_url or None
        self._model = _infer_provider(model, self._base_url)

    def _base_kwargs(self, messages: list[dict]) -> dict:
        """chat 与 instructor 共用的请求参数：模型、清洗后的消息、API Key 与地址。"""
        kwargs: dict = {"model": self._model, "messages": self._sanitize(messages)}
        if self._api_key:
            kwargs["api_key"] = self._api_key
        if self._base_url:
            kwargs["api_base"] = self._base_url
        return kwargs

    @staticmethod
    def _build_response(content: str, reasoning_content, tool_calls: list[ToolCall],
                        finish_reason: str, usage, raw=None) -> LLMResponse:
        """组装统一响应：有工具调用时 finish_reason 记为 tool_calls（截断的 length 除外）。"""
        if tool_calls and finish_reason != "length":
            finish_reason = "tool_calls"
        return LLMResponse(
            content=content,
            reasoning_content=reasoning_content,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
            total_tokens=getattr(usage, "total_tokens", 0) or 0,
            raw=raw,
        )

    @staticmethod
    def _sanitize(messages: list[dict]) -> list[dict]:
        """过滤顶层 null 字段，避免兼容性问题"""
        drop_if_null = {"refusal", "annotations", "audio", "function_call", "reasoning_content"}
        result = []
        for msg in messages:
            cleaned = {k: v for k, v in msg.items() if not (k in drop_if_null and v is None)}
            if cleaned.get("content") is None:
                cleaned["content"] = ""
            result.append(cleaned)
        return result

    @staticmethod
    def _extract_response_reasoning(message) -> str | None:
        """从 LiteLLM/OpenAI 响应里提取 reasoning content。"""
        reasoning = getattr(message, "reasoning_content", None)
        if reasoning:
            return reasoning
        provider_fields = getattr(message, "provider_specific_fields", None)
        if isinstance(provider_fields, dict):
            reasoning = provider_fields.get("reasoning_content")
            if reasoning:
                return reasoning
        return None

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        json_mode: bool = False,
        temperature: float | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        """
        发送消息，返回统一格式的响应。

        Args:
            messages:    消息列表
            tools:       工具 schema 列表
            json_mode:   为 True 时强制 LLM 输出合法 JSON
            temperature: 温度参数，越低越确定性输出
            on_delta: 传入时使用 LiteLLM 流式接口并逐块回调正文
        """
        check_cancelled()

        kwargs = self._base_kwargs(messages)
        if self._proxy_url:
            kwargs["proxy"] = self._proxy_url

        # 工具调用
        if tools:
            kwargs["tools"] = tools

        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        # 温度参数
        if temperature is not None:
            kwargs["temperature"] = temperature

        if on_delta is not None:
            return self._chat_stream(kwargs, on_delta)

        # 重试逻辑
        max_retries = 3
        last_error = None

        for attempt in range(max_retries):
            check_cancelled()
            try:
                response = completion(**kwargs)
                check_cancelled()
                break
            except TaskCancelledError:
                raise
            except (RateLimitError, ServiceUnavailableError, APIConnectionError, APIError) as e:
                last_error = e
                if attempt < max_retries - 1:
                    wait = 2 ** attempt
                    reason = (f"请求失败（{type(e).__name__}）"
                              if isinstance(e, (RateLimitError, ServiceUnavailableError, APIConnectionError))
                              else f"API 错误（{e.status_code}）")
                    logger.warning(f"LiteLLM {reason}，第 {attempt + 1} 次重试，等待 {wait}s...")
                    check_cancelled()
                    interruptible_sleep(wait)
            except Exception as e:
                # 未知异常直接抛出，不使用 break（避免 UnboundLocalError）
                raise RuntimeError(f"LiteLLM 调用失败: {e}") from e
        else:
            raise RuntimeError(f"LiteLLM 连续 {max_retries} 次失败: {last_error}")

        # 解析响应
        choice = response.choices[0]
        message = choice.message
        reasoning_content = self._extract_response_reasoning(message)

        # 提取工具调用
        tool_calls = []
        if message.tool_calls:
            for tc in message.tool_calls:
                tool_calls.append(ToolCall(
                    id=tc.id,
                    name=tc.function.name,
                    arguments=tc.function.arguments,
                ))

        result = self._build_response(message.content or "", reasoning_content, tool_calls,
                                      choice.finish_reason, getattr(response, "usage", None), raw=response)
        logger.info(f"LiteLLM 响应成功: {result.total_tokens} tokens")
        return result

    def _chat_stream(self, kwargs: dict, on_delta: Callable[[str], None]) -> LLMResponse:
        """逐块转发正文，并拼装工具调用和最终用量供 ReAct 循环使用。"""
        contents: list[str] = []
        reasoning: list[str] = []
        tool_parts: dict[int, dict[str, str]] = {}
        finish_reason = "stop"
        usage = None
        kwargs = {**kwargs, "stream": True, "stream_options": {"include_usage": True}}
        stream = None
        try:
            check_cancelled()
            stream = completion(**kwargs)
            for chunk in stream:
                check_cancelled()
                usage = getattr(chunk, "usage", None) or usage
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                choice = choices[0]
                delta = choice.delta
                content = getattr(delta, "content", None)
                if content:
                    contents.append(content)
                    on_delta(content)
                    check_cancelled()
                reason = self._extract_response_reasoning(delta)
                if reason:
                    reasoning.append(reason)
                for part in getattr(delta, "tool_calls", None) or []:
                    item = tool_parts.setdefault(part.index, {"id": "", "name": "", "arguments": "", "thought_signature": ""})
                    item["id"] += getattr(part, "id", None) or ""
                    function = getattr(part, "function", None)
                    if function:
                        item["name"] += getattr(function, "name", None) or ""
                        item["arguments"] += getattr(function, "arguments", None) or ""
                    item["thought_signature"] += getattr(part, "thought_signature", None) or ""
                finish_reason = choice.finish_reason or finish_reason
        except TaskCancelledError:
            if stream is not None and hasattr(stream, "close"):
                try:
                    stream.close()
                except Exception:
                    pass
            raise
        except Exception as exc:
            raise RuntimeError(f"LiteLLM 流式调用失败: {exc}") from exc

        tool_calls = [
            ToolCall(id=item["id"], name=item["name"], arguments=item["arguments"],
                     thought_signature=item["thought_signature"] or None)
            for _, item in sorted(tool_parts.items())
        ]
        if usage is None:
            logger.warning("LiteLLM 流式响应未返回 token 用量")
        return self._build_response("".join(contents), "".join(reasoning) or None, tool_calls, finish_reason, usage)

    def make_instructor_kwargs(self, messages: list[dict], temperature: float = 0.1) -> dict:
        """
        返回给 instructor 用的基础 kwargs（model、messages、api 配置）。
        调用方追加 response_model / max_retries 等参数后传给 instructor client。
        """
        return {**self._base_kwargs(messages), "temperature": temperature}

    def reload(self) -> None:
        """从最新运行配置热刷新 API Key、Base URL、代理与模型名称，无需重启服务。"""
        from qrclaw import config

        llm = config.settings.llm
        self._configure(llm.api_key, llm.model, llm.base_url, llm.api_base, llm.proxy_url)
        logger.info(f"LiteLLM 渠道已热更新: model={self._model}")

