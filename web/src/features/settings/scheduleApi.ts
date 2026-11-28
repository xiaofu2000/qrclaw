import { jsonBody, type ApiClient } from '../../lib/api'

/** 一次心跳执行的记录（新的在前，最多保留 20 条）。 */
export type HeartbeatRecord = {
  started_at: string | null
  ended_at: string | null
  /** done 完成 / skipped 没有任务而跳过 / failed 失败 / canceled 服务停止时被中断 */
  status: 'done' | 'skipped' | 'failed' | 'canceled' | string
  tasks: string[]
  result: string
  reason: string
  /** schedule 按间隔自动执行 / manual 在设置页点「立即执行一次」 */
  trigger: 'schedule' | 'manual' | string
}

/** 最近一次定时整理记忆的触发情况。 */
export type DreamScheduleRecord = {
  date: string
  scheduled_for: string | null
  at: string | null
  /** started 已发起（超时兜底发起时 reason 写明原因）/ skipped 跳过（见 reason）/ failed 出错 */
  status: 'started' | 'skipped' | 'failed' | string
  dream_id: string | null
  reason: string
  /** 发起的那次整理现在的状态（pending / running / completed / failed / canceled） */
  dream_status?: string | null
}

export type ScheduleStatus = {
  now: string
  scheduler_running: boolean
  heartbeat: {
    enabled: boolean
    interval: number
    effective_interval: number
    file: string
    file_exists: boolean
    has_tasks: boolean
    running: boolean
    last_run_at: string | null
    next_run_at: string | null
    history: HeartbeatRecord[]
  }
  dream_schedule: {
    enabled: boolean
    time: string
    next_run_at: string | null
    last_date: string | null
    last: DreamScheduleRecord | null
  }
}

export type RunHeartbeatResult = { started: boolean; reason: string; status: ScheduleStatus }

/** 定时任务接口：/v1/schedule 下的状态与立即执行心跳。 */
export function createScheduleApi(api: Pick<ApiClient, 'request'>) {
  return {
    getStatus(signal?: AbortSignal) {
      return api.request<ScheduleStatus>('/v1/schedule/status', { signal })
    },
    runHeartbeat() {
      return api.request<RunHeartbeatResult>('/v1/schedule/heartbeat/run', jsonBody('POST', {}))
    },
  }
}
