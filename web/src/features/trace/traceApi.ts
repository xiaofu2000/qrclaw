import { sessionPath, type ApiClient } from '../../lib/api'
import type { TraceDetail, TraceList } from './types'

/** 运行轨迹接口；只依赖通用的 request，主会话和子会话（sub-...）都能查。 */
export function createTraceApi(api: Pick<ApiClient, 'request'>) {
  return {
    listTraces(sessionId: string, signal?: AbortSignal) {
      return api.request<TraceList>(`${sessionPath(sessionId)}/traces`, { signal })
    },
    getTrace(sessionId: string, index: number, signal?: AbortSignal) {
      return api.request<TraceDetail>(`${sessionPath(sessionId)}/traces/${index}`, { signal })
    },
  }
}

export type TraceApi = ReturnType<typeof createTraceApi>
