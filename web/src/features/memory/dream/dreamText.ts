import type { DreamDetail, DreamSessionState, DreamStage, DreamSummary, DreamTrigger, DreamUsage } from './types'

/** 正在排队或运行：这时才需要轮询进度。 */
export const isActive = (dream?: Pick<DreamSummary, 'status'> | null) => !!dream && (dream.status === 'pending' || dream.status === 'running')

/**
 * 分析员的名字和后端一致：按会话在任务里的顺序编号 analyzer-01、analyzer-02……（见 dream.py 的 _analyze_one）。
 * 分析员跑完才会把名字写进 sessions[i].agent，所以运行中按序号推出来。
 */
export const analyzerName = (session: DreamSessionState, index: number) => session.agent || `analyzer-${String(index + 1).padStart(2, '0')}`
export const ORGANIZER = 'organizer'

/** 整个流程的五个阶段；kind 标明这一步是固定代码、Agent 还是你自己。 */
export const STAGES: { id: DreamStage; title: string; kind: 'code' | 'agent' | 'human'; kindLabel: string; detail: string }[] = [
  { id: 'prepare', title: '准备', kind: 'code', kindLabel: '固定代码', detail: '挑会话、复制一份记忆库副本、拼出每个会话的完整记录' },
  { id: 'analyze', title: '分析', kind: 'agent', kindLabel: 'Agent · 多个分析员', detail: '每个会话一个分析员，各读各的会话，补充、更正副本里的记忆' },
  { id: 'organize', title: '整理', kind: 'agent', kindLabel: 'Agent · 一个整理员', detail: '通读整个副本，合并重复、解决矛盾、修正链接' },
  { id: 'check', title: '检查', kind: 'code', kindLabel: '固定代码', detail: '检查页面格式和大小，执行「已合并」标记，生成新旧对比' },
  { id: 'done', title: '你来决定', kind: 'human', kindLabel: '人工确认', detail: '查看结果，切换到新库或放弃' },
]

export type StageState = 'done' | 'current' | 'waiting' | 'failed'
/** 每个阶段现在的状态：已完成、进行中、还没到、在这里失败或取消。 */
export function stageStates(dream: Pick<DreamDetail, 'status' | 'stage' | 'applied_at' | 'archived_at'>): StageState[] {
  const current = Math.max(0, STAGES.findIndex(stage => stage.id === dream.stage))
  return STAGES.map((_, index) => {
    if (dream.status === 'completed') return index < STAGES.length - 1 || dream.applied_at || dream.archived_at ? 'done' : 'current'
    if (index < current) return 'done'
    if (index > current) return 'waiting'
    return dream.status === 'failed' || dream.status === 'canceled' ? 'failed' : 'current'
  })
}

export const dreamStatusLabels: Record<string, string> = { pending: '排队中', running: '进行中', completed: '已完成，等你确认', failed: '失败', canceled: '已取消' }
type StatusFields = Pick<DreamSummary, 'status' | 'applied_at' | 'archived_at' | 'partial_reason'>
/** 只完成了一部分、还没切换也没放弃：整理员没跑完，但结果照常可以检查和切换。 */
export const isPartialPending = (dream: StatusFields) => dream.status === 'completed' && !!dream.partial_reason && !dream.applied_at && !dream.archived_at
/** 任务的总体状态，已切换、已放弃优先显示。 */
export function dreamStatusText(dream: StatusFields) {
  if (dream.applied_at) return '已切换到新库'
  if (dream.archived_at) return '已放弃'
  if (isPartialPending(dream)) return '部分完成，等你确认'
  return dreamStatusLabels[dream.status] || dream.status
}
/** 状态标签的样式类：部分完成额外加 partial，用提醒色。 */
export const dreamStatusClass = (dream: StatusFields) => `dream-status ${dream.status}${isPartialPending(dream) ? ' partial' : ''}`
export const agentStatusLabels: Record<string, string> = { pending: '等待中', running: '运行中', done: '已完成', failed: '失败', skipped: '已跳过', canceled: '已取消', incomplete: '没整理完' }
export const triggerLabels: Record<DreamTrigger, string> = { manual: '手动', schedule: '定时', chat: '对话触发' }
export const triggerText = (trigger?: string) => triggerLabels[(trigger || 'manual') as DreamTrigger] || trigger || '手动'

export const numberText = (value?: number) => (value || 0).toLocaleString('zh-CN')
export const usageText = (usage?: DreamUsage | null) => usage ? `输入 ${numberText(usage.input_tokens)} · 输出 ${numberText(usage.output_tokens)} token` : '没有记录'
export const timeText = (value?: string | null) => value ? new Date(value).toLocaleString('zh-CN') : '—'
/** 去掉小数末尾的 0：19.40 → 19.4，93.0 → 93。 */
const trimmed = (value: number, digits: number) => String(Number(value.toFixed(digits)))
/** 粗略的大数：不到 1 万照写（取整到百），以上写成「3.8 万」「93 万」「1.2 亿」。 */
export function roughText(value?: number) {
  const number = Math.max(0, value || 0)
  // 先按「万」取整再判断：9999.9999 万会进位成 10000 万，这时也要写成亿。
  if (number >= 1e8 || Math.round(number / 1e4) >= 1e4) return `${trimmed(number / 1e8, 1)} 亿`
  if (number >= 1e4) return `${trimmed(number / 1e4, number >= 1e6 ? 0 : 1)} 万`
  return numberText(number >= 1000 ? Math.round(number / 100) * 100 : Math.round(number))
}
/** 字节数写成好读的大小：不到 1 KB 写字节，不到 1 MB 写 KB，再往上写 MB。 */
export function bytesText(value?: number) {
  const bytes = Math.max(0, value || 0)
  if (bytes < 1024) return `${bytes} 字节`
  if (bytes < 1024 * 1024) return `${trimmed(bytes / 1024, bytes < 10 * 1024 ? 1 : 0)} KB`
  return `${trimmed(bytes / 1024 / 1024, 1)} MB`
}
/** 占上限的百分比；上限无效时返回 null。 */
export const shareText = (value: number, limit: number) => limit > 0 ? `${Math.round(value / limit * 100)}%` : null

/** 用大白话解释每个工具在做什么，方便对照过程记录。 */
export const toolExplain: Record<string, string> = {
  memory_list: '列出副本里的全部页面',
  memory_read: '读一个页面的正文',
  memory_search: '按关键词在副本里找页面',
  memory_create: '新建一个页面',
  memory_str_replace: '把页面里的一段原文换成新文字',
  memory_update_meta: '改页面的摘要、标签或关联',
  memory_mark_merged: '把一页标记为「已合并到某页」（真正删除交给代码检查）',
  transcript_read: '读分配给自己的会话记录',
}
export const changeLabels: Record<string, string> = { create: '新建', update: '修改正文', update_meta: '改属性', mark_merged: '标记合并' }
