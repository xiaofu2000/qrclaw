"""主 Agent 的「整理记忆」工具：用户在对话里说「整理一下记忆」时，在后台发起一次记忆整理（做梦）。

只给主 Agent 用：子 Agent 和做梦的两个角色（分析员、整理员）都看不到它。
工具发起后立即返回，不等整理完成；整理结果要用户在「记忆库 → 整理记忆」里确认后才生效。
"""
from pydantic import BaseModel, Field

from qrclaw.logger import get_logger
from qrclaw.tools.call_context import report_tool_detail
from qrclaw.tools.registry import AgentType, register

logger = get_logger("qrclaw.tools.dream_trigger")

WHERE_TO_LOOK = "可以到「记忆库 → 整理记忆」查看进度，整理结果需要你确认（切换）后才会生效。"


class StartMemoryDreamArgs(BaseModel):
    """可选的整理要求，会原样交给分析员和整理员。"""
    instructions: str = Field(default="", max_length=4000,
                              description="用户对这次整理的额外要求（例如「重点合并部署相关的页面」）；没有就留空")


def _get_dreams():
    """只访问当前工作空间，不能由模型指定目录。"""
    from qrclaw.memory.wiki import WikiMemory
    from qrclaw.run_context import get_workspace
    from qrclaw.workspace import Workspace
    return WikiMemory.for_workspace((get_workspace() or Workspace("default")).memory_dir).dreams


@register(
    description=("在后台发起一次长期记忆整理（做梦）：回顾最近的对话，合并重复、修正过时或矛盾的记忆页面。"
                 "用户说「整理一下记忆」「整理记忆」「做个梦」「回顾一下最近的对话更新记忆」之类的话时调用。"
                 "调用后立即返回，不等整理完成；不要为了日常问答自行调用。"),
    args_model=StartMemoryDreamArgs,
    agents=[AgentType.MAIN],
)
def start_memory_dream(instructions: str = "") -> str:
    """发起后立即返回说明文字：已开始，或为什么没开始。"""
    from qrclaw.memory.wiki.dream import DreamTooLarge  # 延迟导入：工具注册时不加载做梦模块
    try:
        dreams = _get_dreams()
        active = dreams.active()
        if active is not None:
            return f"没有开始新的整理：已经有一次记忆整理正在进行（{active['id']}）。{WHERE_TO_LOOK}"
        # 当前会话还在进行，不参与整理；命令行模式不登记运行中的会话，所以在这里明确排除。
        from qrclaw.run_context import get_session
        current_id = getattr(get_session(), "session_id", None)
        session_ids = [item["id"] for item in dreams.candidates() if item["selected"] and item["id"] != current_id]
        dream = dreams.start(session_ids, instructions, trigger="chat")
    except DreamTooLarge as exc:
        # 记忆库太大：和会话无关，原因本身已说明该怎么办。
        return f"没有开始整理：{exc}"
    except ValueError as exc:
        # 没有候选会话：当前这个对话正在进行，要等聊完才能被整理。
        return (f"没有开始整理：{exc}。正在进行的对话（包括当前这个）不会被整理，"
                "等对话结束后再试，或到「记忆库 → 整理记忆」手动挑选会话。")
    except RuntimeError as exc:
        return f"没有开始新的整理：{exc}。{WHERE_TO_LOOK}"
    except Exception as exc:
        logger.error("发起记忆整理失败：%s", exc, exc_info=True)
        return f"错误：发起记忆整理失败 — {exc}"
    report_tool_detail(dream_id=dream["id"])
    count = len(dream["sessions"])
    return f"已在后台开始整理记忆（{dream['id']}），这次会回顾 {count} 个会话。{WHERE_TO_LOOK}"
