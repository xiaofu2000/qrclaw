import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ApiClient } from '../../lib/api'
import { createScheduleApi, type ScheduleStatus } from './scheduleApi'

/** 心跳正在执行时，每隔几秒重新读一次状态，执行完就能看到结果。 */
export const SCHEDULE_POLL_MS = 3000

const errorText = (failure: unknown) => (failure as { message?: string } | null)?.message || String(failure)

/**
 * 读取定时任务状态（心跳、定时整理记忆）。
 * 切换工作空间（workspaceKey 变化）或保存了配置（configKey 换成新对象）时重新读取；心跳执行中会自动轮询直到结束。
 */
export function useScheduleStatus(api: Pick<ApiClient, 'request'> | undefined, visible: boolean,
  workspaceKey: string = '', configKey: unknown = null) {
  const scheduleApi = useMemo(() => (api ? createScheduleApi(api) : null), [api])
  const [status, setStatus] = useState<ScheduleStatus | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [starting, setStarting] = useState(false)
  const [tick, setTick] = useState(0)
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  const refresh = useCallback(() => setTick(value => value + 1), [])

  useEffect(() => {
    if (!visible || !scheduleApi) return
    let disposed = false
    const controller = new AbortController()
    setLoading(true)
    scheduleApi.getStatus(controller.signal).then(next => {
      if (disposed) return
      setStatus(next)
      setError('')
      if (next.heartbeat.running) timerRef.current = setTimeout(() => setTick(value => value + 1), SCHEDULE_POLL_MS)
    }).catch(failure => {
      if (disposed || failure?.name === 'AbortError') return
      setError(`读取定时任务状态失败：${errorText(failure)}`)
    }).finally(() => {
      if (!disposed) setLoading(false)
    })
    return () => {
      disposed = true
      controller.abort()
      if (timerRef.current) clearTimeout(timerRef.current)
      timerRef.current = null
    }
  }, [scheduleApi, visible, workspaceKey, configKey, tick])

  /** 立即在后台执行一次心跳，不等执行完；之后自动轮询看结果。 */
  async function runHeartbeat() {
    if (!scheduleApi || starting) return
    setStarting(true)
    setError('')
    setNotice('')
    try {
      const result = await scheduleApi.runHeartbeat()
      setStatus(result.status)
      setNotice(result.started ? '心跳任务已在后台开始执行，完成后结果会显示在下方' : result.reason)
      if (result.started) refresh()
    } catch (failure) {
      setError(errorText(failure))
    } finally {
      setStarting(false)
    }
  }

  return { status, loading, error, notice, starting, refresh, runHeartbeat, available: Boolean(scheduleApi) }
}

export type ScheduleModel = ReturnType<typeof useScheduleStatus>
