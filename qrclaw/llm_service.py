"""
LLM service boundary.

Orchestration and memory code call the configured provider through this service
instead of importing the global provider directly.
"""
from __future__ import annotations

from typing import Any, Callable, TypeVar

from qrclaw import trace
from qrclaw.providers.base import LLMProvider, LLMResponse

T = TypeVar("T")


class LLMService:
    """Thin adapter around the configured provider."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        json_mode: bool = False,
        temperature: float | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        """调用当前 Provider；需要逐块正文时传入 on_delta。

        绑定了会话的任务运行中，每次调用都记入运行轨迹（见 qrclaw/trace.py），记录失败不影响调用。
        """
        kwargs = dict(
            messages=messages,
            tools=tools,
            json_mode=json_mode,
            temperature=temperature,
        )
        if on_delta is not None:
            kwargs["on_delta"] = on_delta
        pending = trace.begin(messages, tools, model=self.model_name, json_mode=json_mode,
                              temperature=temperature, stream=on_delta is not None)
        try:
            response = self.provider.chat(**kwargs)
        except BaseException as exc:
            trace.finish(pending, error=exc)
            raise
        trace.finish_response(pending, response)
        return response

    def structured(
        self,
        messages: list[dict],
        response_model: type[T],
        temperature: float = 0.1,
        max_retries: int = 3,
    ) -> T:
        """Call the provider through instructor and parse a structured model."""
        import instructor

        client = instructor.patch(
            create=self.create_openai_like,
            mode=instructor.Mode.MD_JSON,
        )
        return client(
            messages=messages,
            response_model=response_model,
            temperature=temperature,
            max_retries=max_retries,
        )

    def create_openai_like(self, messages: list[dict], **kwargs: Any):
        """Adapter used by instructor.patch(create=...)."""
        response = self.chat(
            messages=messages,
            temperature=kwargs.get("temperature"),
        )
        return _MockOpenAIResponse(response.content or "", self.model_name)

    @property
    def model_name(self) -> str:
        return str(getattr(self.provider, "_model", "") or "unknown")

    def make_instructor_kwargs(self, messages: list[dict], temperature: float = 0.1) -> dict:
        """Compatibility bridge for providers that expose instructor kwargs."""
        if not hasattr(self.provider, "make_instructor_kwargs"):
            raise RuntimeError("当前 provider 不支持 instructor 结构化调用")
        return self.provider.make_instructor_kwargs(messages, temperature=temperature)

    def is_provider_type(self, provider_type: type) -> bool:
        return isinstance(self.provider, provider_type)


class _MockChoice:
    def __init__(self, content: str):
        self.message = type("Message", (), {"content": content})()
        self.finish_reason = "stop"
        self.index = 0


class _MockUsage:
    prompt_tokens = 0
    completion_tokens = 0
    total_tokens = 0


class _MockOpenAIResponse:
    def __init__(self, content: str, model: str):
        self.choices = [_MockChoice(content)]
        self.model = model
        self.usage = _MockUsage()


def get_llm_service() -> LLMService:
    from qrclaw.providers import provider

    return LLMService(provider)
