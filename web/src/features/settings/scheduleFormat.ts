import type { DreamScheduleRecord } from './scheduleApi'

/** 定时任务状态的文字说明，设置页和测试共用。 */
export const HEARTBEAT_STATUS: Record<string, string> = { done: '完成', skipped: '跳过', failed: '失败', canceled: '被中断' }
const DREAM_TRIGGER_STATUS: Record<string, string> = { started: '已发起整理', skipped: '跳过了', failed: '出错了' }
const DREAM_STATUS: Record<string, string> = {
  pending: '排队中', running: '整理中', completed: '已完成，等你检查', failed: '失败', canceled: '已取消',
}

/** "2026-11-28T03:00:00" → "11-28 03:00"；空值显示「—」。 */
export function formatScheduleTime(iso: string | null | undefined) {
  if (!iso) return '—'
  return iso.slice(5, 16).replace('T', ' ')
}

/** 秒数换成好读的说法，例如 3600 → 1 小时、90 → 1 分 30 秒。 */
export function describeInterval(seconds: number) {
  if (!Number.isFinite(seconds) || seconds <= 0) return '—'
  const hours = Math.floor(seconds / 3600)
  const minutes = Math.floor((seconds % 3600) / 60)
  const rest = Math.floor(seconds % 60)
  return [hours && `${hours} 小时`, minutes && `${minutes} 分`, rest && `${rest} 秒`].filter(Boolean).join(' ') || '—'
}

/** 定时整理的上次触发情况，用一句大白话说清楚。 */
export function describeDreamRecord(record: DreamScheduleRecord | null) {
  if (!record) return '还没有触发过'
  const head = `${formatScheduleTime(record.at)} ${DREAM_TRIGGER_STATUS[record.status] ?? record.status}`
  if (record.status === 'started') {
    const state = record.dream_status ? `（${DREAM_STATUS[record.dream_status] ?? record.dream_status}）` : ''
    const why = record.reason ? `（${record.reason}）` : ''
    return `${head}${why}${state}，到「记忆库 → 整理记忆」查看结果`
  }
  return record.reason ? `${head}：${record.reason}` : head
}
