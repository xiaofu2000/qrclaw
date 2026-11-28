"""
上下文压缩模块。

压缩策略：递归摘要 + 目标范围控制
- 目标范围：压缩后（摘要 + 短期记忆）占上下文窗口的 20%~25%
- 保留窗口：从最新消息往前选，只限制 tokens（不限制条数）
- 递归摘要：检测旧摘要，有则合并一起压缩，保证信息不丢失

Token 计算：使用 litellm token_counter，按当前模型选择分词器
"""
from collections import deque
from filelock import FileLock
from qrclaw.memory.token_utils import count_messages_tokens, count_text_tokens
from qrclaw.config import (
    COMPRESS_SUMMARY_TARGET_TOKENS, COMPRESS_RECENT_MAX_TOKENS,
    COMPRESS_TARGET_MIN_RATIO, COMPRESS_TARGET_MAX_RATIO,
    _MODEL_MAX_TOKENS,
)
from qrclaw.logger import get_logger

logger = get_logger("qrclaw.memory.compressor")


def count_tokens(messages: list[dict]) -> int:
    """计算消息列表的 token 数（基于 litellm token_counter）"""
    return count_messages_tokens(messages)


def _msg_token_count(msg: dict) -> int:
    """计算单条消息的 token 数"""
    return count_messages_tokens([msg])


SUMMARIZE_PROMPT = """请把下面的对话内容整理成结构化摘要，要求：
1. 按以下分类输出，没有内容的分类可以省略
2. 保留所有关键信息，不要遗漏重要细节
3. 语言简洁，不要废话
4. 控制摘要长度，目标约 {target_tokens} tokens

格式：
【用户信息】用户的基本信息、身份、偏好等
【已完成任务】已经完成的操作和结果
【关键结论】重要的决策、发现、约定
【待处理事项】还没完成的任务

对话内容：
{history}
"""


def _summary_text(msg: dict) -> str:
    """交给摘要模型的单条消息文字：附件只写 [附件: 文件名]，不放图片或文件内容。"""
    from qrclaw.attachments import attachment_note
    content = msg.get("content", "")
    if isinstance(content, list):
        # 兼容外部写入的 content parts：只保留文字部分。
        content = "\n".join(str(part.get("text") or "") for part in content
                            if isinstance(part, dict) and part.get("type") == "text")
    note = attachment_note(msg.get("attachments") or [])
    return f"{content} {note}".strip() if note else str(content)


def _pick_recent(messages: list[dict], max_tokens: int = None) -> tuple[list[dict], list[dict]]:
    """
    从最新消息往前选，只限制 tokens（不限制条数）。
    保证 tool_calls(assistant) 和对应的 tool 消息不被拆分。

    返回 (recent, old)：recent 是保留的，old 是要压缩的。
    """
    if max_tokens is None:
        max_tokens = COMPRESS_RECENT_MAX_TOKENS

    # 使用 deque 高效地在头部插入
    recent = deque()
    token_count = 0

    for msg in reversed(messages):
        t = _msg_token_count(msg)
        if token_count + t > max_tokens:
            break
        recent.appendleft(msg)  # deque.appendleft 是 O(1)
        token_count += t

    # 确保不在 tool_calls 组中间截断：
    # 如果 recent 的第一条是 role=tool，说明对应的 assistant(tool_calls) 被切到 old 里了
    # 需要把这些孤立的 tool 消息也移到 old
    while recent and recent[0].get("role") == "tool":
        recent.popleft()

    # 转换为列表
    recent_list = list(recent)
    old = messages[:len(messages) - len(recent_list)]
    logger.debug(f"保留窗口: {len(recent_list)} 条, {token_count} tokens; 待压缩: {len(old)} 条")
    return recent_list, old


def summarize(session) -> bool:
    """
    递归摘要压缩：
    1. 从最新消息往前选，只限制 tokens
    2. 检测是否有旧摘要，有则合并进待压缩内容（递归摘要）
    3. 调用 LLM 生成新摘要
    4. 检查总长度是否在 20%~25% 范围内，必要时调整
    返回是否实际替换了历史消息。
    """
    logger.info("开始压缩历史消息")

    # 计算目标范围
    target_min = int(_MODEL_MAX_TOKENS * COMPRESS_TARGET_MIN_RATIO)
    target_max = int(_MODEL_MAX_TOKENS * COMPRESS_TARGET_MAX_RATIO)
    logger.debug(f"目标范围: {target_min} ~ {target_max} tokens ({COMPRESS_TARGET_MIN_RATIO*100:.0f}% ~ {COMPRESS_TARGET_MAX_RATIO*100:.0f}%)")

    original_messages = list(session.messages)
    recent, old = _pick_recent(original_messages)

    if not old:
        logger.warning("没有旧消息可压缩，跳过")
        return False

    from qrclaw.run_context import get_extractor, is_sub_agent
    extractor = get_extractor()
    if (not is_sub_agent() and extractor is not None and extractor.session is not None
            and extractor.session._path == session._path):
        # 先持久化原文，再允许摘要替换历史；保存失败时保留原始会话。
        extractor.preserve_before_compression(original_messages)

    # 检测 old 里是否有旧摘要（递归摘要：旧摘要一起参与本次压缩）
    has_old_summary = any(
        msg.get("role") == "assistant" and str(msg.get("content", "")).startswith("[SUMMARY]")
        for msg in old
    )
    if has_old_summary:
        logger.info("检测到旧摘要，合并进行递归压缩")

    history_text = "\n\n".join(
        f"[{msg.get('role', 'unknown')}]: {_summary_text(msg)}"
        for msg in old
        if msg.get("content") or msg.get("attachments")
    )

    try:
        from qrclaw.llm_service import get_llm_service
        logger.debug(f"调用 LLM 生成摘要，目标: {COMPRESS_SUMMARY_TARGET_TOKENS} tokens")
        resp = get_llm_service().chat([
            {"role": "user", "content": SUMMARIZE_PROMPT.format(
                history=history_text,
                target_tokens=COMPRESS_SUMMARY_TARGET_TOKENS,
            )}
        ])
        summary = resp.content
        summary_tokens = count_text_tokens(summary)

        logger.info(f"摘要生成成功，长度: {len(summary)} 字符，{summary_tokens} tokens")
        logger.debug(f"摘要内容预览: {summary[:200]}...")

        # 计算短期记忆的 token 数
        recent_tokens = count_tokens(recent)
        total_tokens = summary_tokens + recent_tokens

        logger.info(f"压缩后总长度: {total_tokens} tokens (摘要 {summary_tokens} + 短期记忆 {recent_tokens})")

        # 检查是否在目标范围内
        if total_tokens > target_max:
            logger.warning(f"压缩后 {total_tokens} tokens 超过上限 {target_max}，减少短期记忆")
            # 减少短期记忆的 token 预算
            available_for_recent = target_max - summary_tokens
            if available_for_recent > 0:
                recent, old = _pick_recent(original_messages, max_tokens=available_for_recent)
                recent_tokens = count_tokens(recent)
                total_tokens = summary_tokens + recent_tokens
                logger.info(f"调整后: {total_tokens} tokens (摘要 {summary_tokens} + 短期记忆 {recent_tokens})")
            else:
                logger.warning("摘要本身已超过上限，保持现状")

        elif total_tokens < target_min:
            logger.info(f"压缩后 {total_tokens} tokens 低于下限 {target_min}，但这是好事，保持现状")

        # 重建 session.messages
        with FileLock(f"{session._path}.lock"):
            session._load_for_update()
            if session.messages != original_messages:
                raise RuntimeError("压缩期间会话内容发生变化，请稍后重试")
            session.messages = [
                {"role": "assistant", "kind": "assistant", "content": f"[SUMMARY] 以下是之前对话的结构化摘要：\n{summary}"},
                *recent,
            ]
            session.history_version += 1
            session.prompt_tokens = count_tokens(session.messages)
            session._save()

        ratio = total_tokens / _MODEL_MAX_TOKENS * 100
        logger.info(f"压缩完成，消息数: {len(session.messages)}，占比: {ratio:.1f}%")
        print(f"  [系统] 上下文压缩完成，占比 {ratio:.1f}%")
        return True

    except Exception as e:
        logger.error(f"压缩失败: {e}", exc_info=True)
        raise
