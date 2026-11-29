import type { MessageChange, MessageDiff, TraceMessage, TraceSummary, TraceTotals, TraceTurn } from './types'

/** 若干次调用的用量与耗时合计。 */
export function sumTraces(items: TraceSummary[]): TraceTotals {
  return items.reduce((sum, item) => ({
    calls: sum.calls + 1,
    prompt: sum.prompt + (item.prompt_tokens || 0),
    completion: sum.completion + (item.completion_tokens || 0),
    total: sum.total + (item.total_tokens || 0),
    durationMs: sum.durationMs + (item.duration_ms || 0),
  }), { calls: 0, prompt: 0, completion: 0, total: 0, durationMs: 0 })
}

/** 按一轮对话分组：相邻且 turn_id 相同的调用归为一轮。 */
export function groupByTurn(items: TraceSummary[]): TraceTurn[] {
  const turns: TraceTurn[] = []
  for (const item of items) {
    const last = turns[turns.length - 1]
    if (last && last.turnId === item.turn_id) last.items.push(item)
    else turns.push({ turnId: item.turn_id, number: turns.length + 1, items: [item], totals: sumTraces([]) })
  }
  for (const turn of turns) turn.totals = sumTraces(turn.items)
  return turns
}

/** 找出用来对比的上一次调用：同一会话里更早的同类调用（如上一步 ReAct）。 */
export function previousComparable(items: TraceSummary[], index: number): TraceSummary | null {
  const position = items.findIndex(item => item.index === index)
  if (position < 0) return null
  const current = items[position]
  for (let i = position - 1; i >= 0; i--) if (items[i].code === current.code) return items[i]
  return null
}

/** 消息的比较键：内容完全相同才算同一条。 */
function messageKey(message: TraceMessage): string {
  return JSON.stringify(message)
}

/**
 * 对比前后两次调用发给模型的 messages：用最长公共子序列找出沿用的消息，
 * 其余的当前消息按「同角色替换了旧消息」记为有变化，否则记为新增；没对上的旧消息记为被去掉。
 */
export function diffMessages(previous: TraceMessage[] | null, current: TraceMessage[]): MessageDiff {
  if (!previous) return { changes: current.map(() => 'new'), kept: 0, added: current.length, changed: 0, removed: 0 }
  const a = previous.map(messageKey), b = current.map(messageKey)
  const n = a.length, m = b.length
  // lcs[i][j]：a[i:] 与 b[j:] 的最长公共子序列长度。
  const lcs = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0))
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
    lcs[i][j] = a[i] === b[j] ? lcs[i + 1][j + 1] + 1 : Math.max(lcs[i + 1][j], lcs[i][j + 1])
  const changes: MessageChange[] = new Array(m).fill('new')
  let removed = 0, changed = 0
  let i = 0, j = 0
  let gapOld: number[] = [], gapNew: number[] = []
  const closeGap = () => {
    // 同一空档里，新消息若能对上一条同角色的旧消息，就是「改了」，否则是「新增」。
    const unused = [...gapOld]
    for (const index of gapNew) {
      const match = unused.findIndex(old => previous[old].role === current[index].role)
      if (match >= 0) { unused.splice(match, 1); changes[index] = 'changed'; changed++ }
    }
    removed += unused.length
    gapOld = []; gapNew = []
  }
  while (i < n || j < m) {
    if (i < n && j < m && a[i] === b[j]) { closeGap(); changes[j] = 'same'; i++; j++ }
    else if (j < m && (i >= n || lcs[i][j + 1] >= lcs[i + 1][j])) gapNew.push(j++)
    else gapOld.push(i++)
  }
  closeGap()
  const kept = changes.filter(change => change === 'same').length
  return { changes, kept, added: m - kept - changed, changed, removed }
}

const ROLE_LABELS: Record<string, string> = { system: '系统提示词', user: '用户', assistant: '助手', tool: '工具结果' }

/** 消息角色的中文名；助手要调用工具时注明。 */
export function roleLabel(message: TraceMessage): string {
  if (message.role === 'assistant' && message.tool_calls?.length) return '助手（要调用工具）'
  return ROLE_LABELS[message.role] ?? message.role
}

/** 把 content 展开成可读文字：多段内容逐段拼接，图片只显示占位。 */
export function messageText(content: unknown): string {
  if (content === null || content === undefined) return ''
  if (typeof content === 'string') return content
  if (Array.isArray(content)) return content.map(part => {
    if (part && typeof part === 'object') {
      const item = part as { type?: string; text?: unknown; image_url?: { url?: unknown } | unknown }
      if (item.type === 'text' && typeof item.text === 'string') return item.text
      if (item.type === 'image_url') {
        const url = typeof item.image_url === 'object' && item.image_url ? (item.image_url as { url?: unknown }).url : item.image_url
        return typeof url === 'string' ? url : '[图片]'
      }
    }
    return typeof part === 'string' ? part : JSON.stringify(part, null, 2)
  }).join('\n')
  return JSON.stringify(content, null, 2)
}

/** 工具参数尽量格式化成多行 JSON，解析不了就原样显示。 */
export function prettyArguments(text: string | undefined | null): string {
  if (!text) return ''
  try { return JSON.stringify(JSON.parse(text), null, 2) } catch { return text }
}

/** 一句话说明这次对比的结果，面向初学者。 */
export function describeDiff(diff: MessageDiff, previous: TraceSummary | null, label: string): string[] {
  if (!previous) return [`这是本会话第一次「${label}」类的调用，下面的消息都是第一次发给模型。`]
  const parts = [`沿用 ${diff.kept} 条`, `新增 ${diff.added} 条`]
  if (diff.changed) parts.push(`改动 ${diff.changed} 条`)
  if (diff.removed) parts.push(`去掉 ${diff.removed} 条`)
  const lines = [`和上一次同类调用（#${previous.index + 1} ${previous.label}）相比：${parts.join('，')}。`]
  if (diff.removed || diff.changed)
    lines.push('有旧消息被去掉或改写：常见原因是上下文压缩把较早的对话换成了摘要，或者系统提示词随当前状态更新了。')
  else if (diff.added)
    lines.push('ReAct 循环就是这样一步步往前走的：把模型上一步的回复和工具执行结果追加到末尾，再把整段对话重新发给模型。')
  return lines
}

/** 各类调用的大白话说明。 */
export const CODE_HINTS: Record<string, string> = {
  react: 'ReAct 推理：模型读完整段对话，决定是直接回答，还是先调用工具；调用了工具，结果会作为新消息进入下一步。',
  compress: '上下文压缩：对话太长快装不下时，把较早的内容交给模型写成摘要，之后的调用用摘要代替原文。',
  router: '路由判断：先让模型判断任务简单（直接进入 ReAct）还是复杂（先拆成多步计划）。',
  replan: '重新规划：计划执行了几步后，让模型看看结果，决定继续、调整还是结束。',
  wiki_select: 'Wiki 检索：让模型从记忆库目录里挑出和当前问题相关的页面。',
  web_summary: '网页摘要：工具抓到网页后，再请模型提炼出要点。',
}

export const formatNumber = (value: number) => (value || 0).toLocaleString('zh-CN')

/** 耗时：一秒以内显示毫秒。 */
export function formatDuration(ms: number): string {
  if (!ms || ms < 1000) return `${ms || 0} 毫秒`
  return `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)} 秒`
}

/** 只显示时分秒。 */
export function formatTime(iso: string): string {
  const match = /T(\d{2}:\d{2}:\d{2})/.exec(iso)
  return match ? match[1] : iso
}
