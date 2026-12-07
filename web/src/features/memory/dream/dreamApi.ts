import { jsonBody, type ApiClient } from '../../../lib/api'
import type { DreamApplyPreview, DreamApplyResult, DreamCandidate, DreamDetail, DreamPage, DreamPreflight, DreamSteps, DreamSummary } from './types'

export type DreamApiClient = Pick<ApiClient, 'request'>
const base = '/v1/wiki/dreams'
const dreamPath = (id: string) => `${base}/${encodeURIComponent(id)}`

/** 记忆整理接口：只做路径和请求体的拼装，失败时由通用请求抛出带 status 的错误（如 404、409）。 */
export function createDreamApi(api: DreamApiClient) {
  return {
    /** 候选会话，selected 是默认勾选。 */
    candidates(signal?: AbortSignal) { return api.request<{ items: DreamCandidate[] }>(`${base}/candidates`, { signal }) },
    /** 发起前预检：记忆库大小、提醒线和拒绝线、预估用量；会话 ID 不存在时返回 400。 */
    preflight(sessionIds: string[], signal?: AbortSignal) {
      return api.request<DreamPreflight>(`${base}/preflight`, { ...jsonBody('POST', { session_ids: sessionIds }), signal })
    },
    /** 发起；已有一次在跑时返回 409，记忆库太大时返回 400。 */
    start(sessionIds: string[], instructions: string) {
      return api.request<DreamDetail>(base, jsonBody('POST', { session_ids: sessionIds, instructions }))
    },
    list(includeArchived = false, signal?: AbortSignal) {
      return api.request<{ items: DreamSummary[] }>(`${base}${includeArchived ? '?include_archived=true' : ''}`, { signal })
    },
    get(id: string, signal?: AbortSignal) { return api.request<DreamDetail>(dreamPath(id), { signal }) },
    /** 某个 Agent 的过程记录；它还没开始时返回 404。 */
    steps(id: string, agent: string, signal?: AbortSignal) {
      return api.request<DreamSteps>(`${dreamPath(id)}/steps/${encodeURIComponent(agent)}`, { signal })
    },
    page(id: string, name: string, signal?: AbortSignal) {
      return api.request<DreamPage>(`${dreamPath(id)}/pages/${encodeURIComponent(name)}`, { signal })
    },
    cancel(id: string) { return api.request<DreamDetail>(`${dreamPath(id)}/cancel`, { method: 'POST' }) },
    applyPreview(id: string) { return api.request<DreamApplyPreview>(`${dreamPath(id)}/apply-preview`) },
    /** 切换时总是带上整理期间原库的改动。 */
    apply(id: string) { return api.request<DreamApplyResult>(`${dreamPath(id)}/apply`, jsonBody('POST', { carry_over: true })) },
    archive(id: string) { return api.request<DreamDetail>(`${dreamPath(id)}/archive`, { method: 'POST' }) },
  }
}
export type DreamApi = ReturnType<typeof createDreamApi>
