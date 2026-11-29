"""QRClaw 运行配置。

启动时从 ~/.qrclaw/config.yaml（或 $QRCLAW_HOME/config.yaml）读取一次，校验类型后生成 ``settings``。
优先级：环境变量 > 配置文件 > 默认值。环境变量只认 ``config_manager.ENV_OVERRIDES`` 列出的名字，
覆盖配置文件里写过的值时记一条警告。配置不再写回环境变量，API Key 不会随环境传给 Shell 或沙箱子进程。

模块级常量（``LITELLM_MODEL``、``COMPRESS_THRESHOLD`` 等）是 ``settings`` 的别名，保留给现有调用方。
修改配置后需要重启进程。
"""
from __future__ import annotations

import json
import math
import os
import re
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator

from qrclaw import config_manager
from qrclaw.config_manager import ENV_OVERRIDES
from qrclaw.logger import get_logger

logger = get_logger("qrclaw.config")


class _Section(BaseModel):
    # 配置文件里多写的键不报错，便于新旧版本共用同一份配置；纯数字的密钥或名称按字符串处理。
    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True)


class AgentSettings(_Section):
    name: str = "QRClaw"
    max_iterations: int = Field(default=100, gt=0)
    plan_enabled: bool = False
    # 本地服务同时执行的对话数上限，超出的请求排队显示「等待执行」。
    max_concurrent_runs: int = Field(default=4, ge=1)


class LLMSettings(_Section):
    provider: str = "litellm"
    api_key: str = ""
    model: str = "gpt-4o"
    base_url: str = ""
    api_base: str = ""
    proxy_url: str = ""
    max_tokens: int = Field(default=485000, gt=0)

    @field_validator("model")
    @classmethod
    def _non_empty_model(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("模型名称不能为空")
        return cleaned


class SearchSettings(_Section):
    tavily_api_key: str = ""


class LogSettings(_Section):
    level: str = "INFO"
    max_days: int = 30
    to_file: bool = True
    to_console: bool = True
    # 控制台默认只显示 WARNING 及以上级别的日志，避免输出太多
    console_level: str = "WARNING"


class HeartbeatSettings(_Section):
    enabled: bool = True
    interval: int = 3600


# 未配置 compress.recent_max_tokens 时，压缩后保留的近期原文按窗口的这个比例计算。
COMPRESS_RECENT_RATIO = 0.12


class CompressSettings(_Section):
    # 默认超过 90% 触发压缩，预留 10% 给后续消息和回复。
    threshold_ratio: float = 0.9
    # 压缩后保留的近期原文 token 预算；不写时按窗口 × COMPRESS_RECENT_RATIO 计算。
    recent_max_tokens: int | None = Field(default=None, gt=0)

    def recent_budget(self, window: int) -> int:
        """近期原文预算：显式配置优先，否则按窗口比例。"""
        return self.recent_max_tokens if self.recent_max_tokens is not None else int(window * COMPRESS_RECENT_RATIO)

    @field_validator("threshold_ratio")
    @classmethod
    def _ratio_in_range(cls, value: float) -> float:
        if not (math.isfinite(value) and 0 < value < 1):
            raise ValueError("压缩触发比例必须大于 0 且小于 1")
        return value


class MemorySettings(_Section):
    """后台自动记忆提取、做梦整理与版本保留策略；token 按正文字符数除以三估算。"""
    # 首次提取前，待处理正文达到该值时不等闲置（长对话兜底）。
    init_threshold: int = Field(default=5000, gt=0)
    # 之后每次提取的长对话兜底阈值。
    update_interval: int = Field(default=5000, gt=0)
    # 至少累计几轮完整对话才按闲置触发。
    min_turns: int = Field(default=3, gt=0)
    # 闲置多久后提取，以及两次提取的最短间隔（秒）。
    idle_seconds: float = Field(default=120, ge=0, allow_inf_nan=False)
    cooldown_seconds: float = Field(default=300, ge=0, allow_inf_nan=False)
    # 页面历史版本：保留天数，以及每页至少保留的最近版本数（当前版本始终保留）。
    history_days: int = Field(default=30, gt=0)
    history_keep: int = Field(default=20, gt=0)
    # 整库版本：保留天数，以及至少保留的最近份数。
    store_versions_days: int = Field(default=30, gt=0)
    store_versions_keep: int = Field(default=5, gt=0)
    # 记忆整理（做梦）：一次最多分析几个会话、没做过梦时取最近几天、几个分析员一组并行、每个 Agent 最多几步、单页上限（字节）。
    dream_max_sessions: int = Field(default=20, gt=0, le=100)
    dream_recent_days: int = Field(default=14, gt=0)
    dream_parallel: int = Field(default=20, gt=0, le=64)
    dream_max_steps: int = Field(default=40, gt=0)
    dream_page_max_bytes: int = Field(default=102400, gt=0)
    # 发起前预检：记忆库页面数或总字节数超过提醒线就提醒（仍可发起）；
    # 预估 token 数超过「llm.max_tokens × dream_max_context_ratio」就拒绝发起，整理员读不完整个库。
    dream_warn_pages: int = Field(default=60, gt=0)
    dream_warn_bytes: int = Field(default=307200, gt=0)
    dream_max_context_ratio: float = Field(default=0.4, gt=0, le=1, allow_inf_nan=False)
    # 定时整理记忆：默认开启，每天到这个本地时间（HH:MM）自动发起一次做梦，结果仍需用户在界面上确认才生效。
    # 开启时还有超时兜底：距上次发起整理超过 48 小时就不等设定时刻直接发起（见 server/scheduler.py 的 DREAM_OVERDUE）。
    dream_schedule_enabled: bool = True
    dream_schedule_time: str = "03:00"

    @field_validator("dream_schedule_time")
    @classmethod
    def _valid_schedule_time(cls, value: str) -> str:
        cleaned = value.strip()
        match = re.fullmatch(r"(\d{1,2}):(\d{2})", cleaned)
        if not match or int(match.group(1)) > 23 or int(match.group(2)) > 59:
            raise ValueError("定时整理时间必须是 HH:MM 格式，例如 03:00")
        return f"{int(match.group(1)):02d}:{match.group(2)}"


class MCPSettings(_Section):
    servers: list[dict[str, Any]] = []
    # 未显式设置时，配置了服务即启用。
    enabled: bool | None = None

    @property
    def active(self) -> bool:
        return bool(self.servers) if self.enabled is None else self.enabled and bool(self.servers)


class Settings(_Section):
    agent: AgentSettings = AgentSettings()
    llm: LLMSettings = LLMSettings()
    search: SearchSettings = SearchSettings()
    log: LogSettings = LogSettings()
    heartbeat: HeartbeatSettings = HeartbeatSettings()
    compress: CompressSettings = CompressSettings()
    memory: MemorySettings = MemorySettings()
    mcp: MCPSettings = MCPSettings()


# 警告里不打印取值：密钥、可能带账号密码的地址、可能带令牌的 MCP 配置。
_SECRET_KEYS = frozenset({"api_key", "tavily_api_key", "servers", "base_url", "api_base", "proxy_url"})


def _file_sections(data: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """整理配置文件内容：空值（YAML 里留空或注释掉全部子项）视为未设置，非映射的配置段忽略并记错误。"""
    sections: dict[str, dict[str, Any]] = {}
    for section, values in data.items():
        if values is None:
            continue
        if not isinstance(values, dict):
            logger.error("配置段 %s 应为映射，已忽略: %r", section, values)
            continue
        sections[section] = {key: value for key, value in values.items() if value is not None}
    return sections


def load_settings(file_data: Mapping[str, Any] | None = None, env: Mapping[str, str] | None = None) -> Settings:
    """合并配置文件与环境变量并校验；参数用于测试注入，省略时读取真实文件和环境。"""
    file_sections = _file_sections(config_manager.read_config_file() if file_data is None else file_data)
    env = os.environ if env is None else env
    data = {section: dict(values) for section, values in file_sections.items()}
    applied: list[tuple[str, str, str]] = []
    for name, (section, key) in ENV_OVERRIDES.items():
        if name in env:
            data.setdefault(section, {})[key] = json.loads(env[name]) if key == "servers" else env[name]
            applied.append((name, section, key))
    settings = Settings.model_validate(data)
    if applied:
        # 按校验后的值比较，环境变量 "100" 与文件里的 100 相同就不算覆盖。
        try:
            from_file: Settings | None = Settings.model_validate(file_sections)
        except ValueError:
            from_file = None  # 文件里的值本身无效、被环境变量纠正时，只提示覆盖，不比较取值
        for name, section, key in applied:
            if key not in file_sections.get(section, {}):
                continue
            before = getattr(getattr(from_file, section), key) if from_file else None
            after = getattr(getattr(settings, section), key)
            if from_file is None or before != after:
                change = "" if key in _SECRET_KEYS or from_file is None else f"（{before!r} → {after!r}）"
                logger.warning("环境变量 %s 覆盖了配置文件中的 %s.%s%s", name, section, key, change)
    return settings


settings = load_settings()

# 压缩后目标范围：摘要 + 短期记忆 = 20%~25% 上下文窗口
COMPRESS_TARGET_MIN_RATIO = 0.20  # 最小 20%，避免压缩太短
COMPRESS_TARGET_MAX_RATIO = 0.25  # 最大 25%，避免压缩效果差


def _compat_constants(s: Settings) -> dict[str, Any]:
    """由 settings 推出的兼容常量；启动时写入模块，热加载时据此刷新各模块里的同名副本。"""
    max_tokens = s.llm.max_tokens  # 模型最大上下文窗口（token数）
    return {
        "AGENT_NAME": s.agent.name,
        "MAX_ITERATIONS": s.agent.max_iterations,
        "PLAN_ENABLED": s.agent.plan_enabled,
        "MAX_CONCURRENT_RUNS": s.agent.max_concurrent_runs,
        "LLM_PROVIDER": s.llm.provider,
        "LITELLM_API_KEY": s.llm.api_key,
        "LITELLM_MODEL": s.llm.model,
        "LITELLM_BASE_URL": s.llm.base_url,
        "LITELLM_API_BASE": s.llm.api_base,
        "LITELLM_PROXY_URL": s.llm.proxy_url,
        "_MODEL_MAX_TOKENS": max_tokens,
        "COMPRESS_THRESHOLD_RATIO": s.compress.threshold_ratio,
        "COMPRESS_THRESHOLD": int(max_tokens * s.compress.threshold_ratio),
        # 摘要目标占 10% 上下文窗口（写进摘要提示词），近期原文默认占 12%
        "COMPRESS_SUMMARY_TARGET_TOKENS": int(max_tokens * 0.10),
        "COMPRESS_RECENT_MAX_TOKENS": s.compress.recent_budget(max_tokens),
        "TAVILY_API_KEY": s.search.tavily_api_key,
        "HEARTBEAT_ENABLED": s.heartbeat.enabled,
        "HEARTBEAT_INTERVAL": s.heartbeat.interval,
        "LOG_LEVEL": s.log.level,
        "LOG_MAX_DAYS": s.log.max_days,
        "LOG_TO_FILE": s.log.to_file,
        "LOG_TO_CONSOLE": s.log.to_console,
        "LOG_CONSOLE_LEVEL": s.log.console_level,
        "MCP_ENABLED": s.mcp.active,
        "MCP_SERVERS": s.mcp.servers,
    }


# ── 兼容别名：现有模块按名字导入这些常量 ─────────────────────────────────────
# 这里只声明名字和类型，方便 IDE 跳转、补全和 grep；取值统一来自 _compat_constants()，
# 由下面的 globals().update 写入（热加载时 reload_settings 同样据此刷新）。
# 增删常量时两处要一起改，test_config.py 会检查两边的名字一致。
AGENT_NAME: str
MAX_ITERATIONS: int
PLAN_ENABLED: bool
MAX_CONCURRENT_RUNS: int
LLM_PROVIDER: str
LITELLM_API_KEY: str
LITELLM_MODEL: str
LITELLM_BASE_URL: str
LITELLM_API_BASE: str
LITELLM_PROXY_URL: str
_MODEL_MAX_TOKENS: int
COMPRESS_THRESHOLD_RATIO: float
COMPRESS_THRESHOLD: int
COMPRESS_SUMMARY_TARGET_TOKENS: int
COMPRESS_RECENT_MAX_TOKENS: int
TAVILY_API_KEY: str
HEARTBEAT_ENABLED: bool
HEARTBEAT_INTERVAL: int
LOG_LEVEL: str
LOG_MAX_DAYS: int
LOG_TO_FILE: bool
LOG_TO_CONSOLE: bool
LOG_CONSOLE_LEVEL: str
MCP_ENABLED: bool
MCP_SERVERS: list[dict[str, Any]]
globals().update(_compat_constants(settings))

_SYNC_MODULES = (
    "qrclaw.providers.litellm_provider",
    "qrclaw.providers",
    "qrclaw.prompt_builder",
    "qrclaw.memory.token_utils",
    "qrclaw.memory.context.runtime.manager",
    "qrclaw.memory.compression.compressor",
    "qrclaw.graph.runner",
    "qrclaw.graph.nodes.react_loop",
    "qrclaw.graph.nodes.plan_executor",
    "qrclaw.server.session_service",
    "qrclaw.web_search.providers.tavily",
    "qrclaw.web_search.runtime",
    "qrclaw.cli.display",
)


def active_env_overrides(env: Mapping[str, str] | None = None) -> list[str]:
    """返回当前正受环境变量覆盖的配置字段列表（如 'llm.model'）。"""
    source = os.environ if env is None else env
    return list(dict.fromkeys(f"{section}.{key}" for name, (section, key) in ENV_OVERRIDES.items() if name in source))


def reload_settings(file_data: Mapping[str, Any] | None = None, env: Mapping[str, str] | None = None) -> Settings:
    """重新加载配置文件与环境变量，原地更新 settings、兼容常量、LLM 渠道与系统提示缓存。"""
    import sys
    import threading

    old_max_concurrent = settings.agent.max_concurrent_runs
    new_settings = load_settings(file_data=file_data, env=env)

    # 原地更新 settings 各配置段，保证 `from qrclaw.config import settings` 的模块同步看到新值
    for section_name in Settings.model_fields:
        setattr(settings, section_name, getattr(new_settings, section_name))

    updated_consts = _compat_constants(settings)
    globals().update(updated_consts)

    for module_name in _SYNC_MODULES:
        module = sys.modules.get(module_name)
        if module is None:
            continue
        for const_name, const_value in updated_consts.items():
            if hasattr(module, const_name):
                setattr(module, const_name, const_value)

    routes_mod = sys.modules.get("qrclaw.server.routes")
    if routes_mod is not None and settings.agent.max_concurrent_runs != old_max_concurrent:
        routes_mod.MAX_CONCURRENT_RUNS = settings.agent.max_concurrent_runs
        routes_mod._run_slots = threading.BoundedSemaphore(settings.agent.max_concurrent_runs)

    providers_mod = sys.modules.get("qrclaw.providers")
    if providers_mod is not None:
        prov = getattr(providers_mod, "provider", None)
        if prov is not None and hasattr(prov, "reload"):
            prov.reload()

    cache_mod = sys.modules.get("qrclaw.memory.context.prompt.cache")
    if cache_mod is not None and hasattr(cache_mod, "invalidate_all_prompt_caches"):
        cache_mod.invalidate_all_prompt_caches()

    return settings

