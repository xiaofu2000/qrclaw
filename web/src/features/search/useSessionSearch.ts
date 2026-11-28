import { useCallback, useEffect, useMemo, useState } from 'react'
import { createSearchApi, type SearchApiClient, type SessionSearchItem } from './searchApi'

/** 停止输入多久后才发请求（毫秒），避免每敲一个字就搜一次。 */
export const SEARCH_DEBOUNCE_MS = 300

type SearchState = {
  /** 这批结果对应的关键词 */
  resultQuery: string
  items: SessionSearchItem[]
  total: number
  loading: boolean
  error: string
}

const IDLE: SearchState = { resultQuery: '', items: [], total: 0, loading: false, error: '' }

/**
 * 侧栏会话搜索：输入防抖，新关键词发出时取消旧请求，只采用最新关键词的结果。
 * workspaceKey 变化（切换工作空间）时按当前关键词重新搜索。
 */
export function useSessionSearch(api: SearchApiClient | undefined, workspaceKey = '', debounceMs = SEARCH_DEBOUNCE_MS) {
  const searchApi = useMemo(() => (api ? createSearchApi(api) : null), [api])
  const [query, setQuery] = useState('')
  const [state, setState] = useState<SearchState>(IDLE)
  const trimmed = query.trim()

  useEffect(() => {
    if (!trimmed || !searchApi) {
      setState(IDLE)
      return
    }
    let disposed = false
    const controller = new AbortController()
    setState(current => ({ ...current, loading: true, error: '' }))
    const timer = setTimeout(() => {
      searchApi.searchSessions(trimmed, 20, controller.signal).then(result => {
        if (!disposed) setState({ resultQuery: trimmed, items: result.items, total: result.total, loading: false, error: '' })
      }).catch(failure => {
        if (disposed || failure?.name === 'AbortError') return
        setState({ resultQuery: trimmed, items: [], total: 0, loading: false, error: `搜索失败：${failure?.message || String(failure)}` })
      })
    }, debounceMs)
    return () => {
      disposed = true
      clearTimeout(timer)
      controller.abort()
    }
  }, [searchApi, trimmed, workspaceKey, debounceMs])

  const clear = useCallback(() => setQuery(''), [])
  // 关键词清空后立即显示空结果，不等副作用把状态清掉。
  const shown = trimmed && searchApi ? state : IDLE

  return {
    query,
    setQuery,
    clear,
    /** 有关键词时列表区显示搜索结果 */
    active: Boolean(trimmed) && Boolean(searchApi),
    available: Boolean(searchApi),
    /** 高亮用的关键词（按空格分开） */
    terms: useMemo(() => trimmed.split(/\s+/).filter(Boolean), [trimmed]),
    ...shown,
  }
}

export type SessionSearchModel = ReturnType<typeof useSessionSearch>
