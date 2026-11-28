import type { ApiClient } from '../../lib/api'

// 侧栏会加载本文件；这里只引入类型，不在运行时引入 api.ts（测试里直接加载侧栏组件时不需要替身）。
// 路径写法与 api.ts 的 sessionPath 相同。
const exportPath = (sessionId: string, format: string) => `/v1/sessions/${encodeURIComponent(sessionId)}/export?format=${format}`

export type SessionSearchMatch = {
  /** 命中消息在会话 messages 里的位置 */
  message_index: number
  role: 'user' | 'assistant' | string
  /** 命中处前后的一小段文字 */
  snippet: string
}

export type SessionSearchItem = {
  id: string
  title: string
  updated_at: string
  /** 命中的消息条数（只命中标题时为 0） */
  match_count: number
  matches: SessionSearchMatch[]
}

export type SessionSearchResult = { items: SessionSearchItem[]; total: number }

export type ExportFormat = 'md' | 'json'

export type SearchApiClient = Pick<ApiClient, 'request' | 'fetchRaw'>

/** 从 Content-Disposition 取文件名：优先 filename*（UTF-8，含中文），其次 filename。 */
export function filenameFromDisposition(header: string | null, fallback: string) {
  if (!header) return fallback
  const encoded = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(header)
  if (encoded) {
    try { return decodeURIComponent(encoded[1].trim()) } catch { /* 编码坏了就用下面的 */ }
  }
  const plain = /filename\s*=\s*"?([^";]+)"?/i.exec(header)
  return plain ? plain[1].trim() : fallback
}

/** 会话搜索与导出接口。 */
export function createSearchApi(api: SearchApiClient) {
  return {
    searchSessions(query: string, limit = 20, signal?: AbortSignal) {
      return api.request<SessionSearchResult>(`/v1/search/sessions?q=${encodeURIComponent(query)}&limit=${limit}`, { signal })
    },
    /**
     * 下载导出文件。必须用 fetchRaw 拿内容：浏览器原生的 <a href> 不带工作空间请求头，
     * 多工作空间时会导出到别的工作空间的会话。
     */
    async exportSession(sessionId: string, format: ExportFormat) {
      const response = await api.fetchRaw(exportPath(sessionId, format))
      if (!response.ok) {
        let detail = `导出失败（${response.status}）`
        try { detail = (await response.json()).detail || detail } catch { /* 不是 JSON 就用状态码 */ }
        throw Object.assign(new Error(detail), { status: response.status })
      }
      const blob = await response.blob()
      return { blob, filename: filenameFromDisposition(response.headers.get('Content-Disposition'), `session-${sessionId}.${format}`) }
    },
  }
}
