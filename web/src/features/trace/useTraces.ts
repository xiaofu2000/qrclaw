import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { TraceApi } from './traceApi'
import { diffMessages, groupByTurn, previousComparable, sumTraces } from './traceModel'
import type { TraceDetail, TraceSummary } from './types'

/** 任务运行中多久刷新一次列表。 */
export const TRACE_POLL_MS = 3000
const EMPTY: TraceSummary[] = []

/**
 * 运行轨迹 ViewModel：读取会话的调用列表，按需读取单条详情及用来对比的上一次同类调用。
 * refreshKey 变化（如会话事件数增加）时重新读取列表；running 时额外定时刷新，不建立长连接。
 */
export function useTraces(api: TraceApi | null, sessionId: string | null, refreshKey: unknown, running: boolean) {
  // 列表和选中项都记下属于哪个会话；切换会话后旧数据立即不再显示，不必等清空生效。
  const [list, setList] = useState<{ sessionId: string; items: TraceSummary[]; error: string } | null>(null)
  const [selection, setSelection] = useState<{ sessionId: string | null; index: number } | null>(null)
  const [details, setDetails] = useState<Record<string, TraceDetail>>({})
  const [detailError, setDetailError] = useState('')
  const epoch = useRef(0)
  const currentList = list && list.sessionId === sessionId ? list : null
  const items = currentList?.items ?? EMPTY
  const selected = selection && selection.sessionId === sessionId ? selection.index : null

  useEffect(() => {
    if (!api || !sessionId) return
    let disposed = false
    let timer: ReturnType<typeof setTimeout> | undefined
    let controller: AbortController | undefined
    async function load() {
      controller?.abort()
      controller = new AbortController()
      const current = ++epoch.current
      try {
        const loaded = await api!.listTraces(sessionId!, controller.signal)
        if (disposed || current !== epoch.current) return
        setList({ sessionId: sessionId!, items: loaded.items, error: '' })
      } catch (reason) {
        if (disposed || current !== epoch.current || (reason as Error)?.name === 'AbortError') return
        // 会话尚未保存或已删除：当作没有记录；其他错误保留已有列表并提示。
        const missing = (reason as { status?: number })?.status === 404
        setList(previous => ({ sessionId: sessionId!, items: missing ? [] : previous?.sessionId === sessionId ? previous.items : [],
          error: missing ? '' : String((reason as Error)?.message ?? reason) }))
      }
      if (disposed || current !== epoch.current) return
      if (running) timer = setTimeout(() => void load(), TRACE_POLL_MS)
    }
    void load()
    return () => {
      disposed = true
      if (timer) clearTimeout(timer)
      controller?.abort()
    }
  }, [api, sessionId, refreshKey, running])

  const current = selected === null ? null : items.find(item => item.index === selected) ?? null
  const previous = selected === null ? null : previousComparable(items, selected)
  const detailKey = (index: number) => `${sessionId}:${index}`
  const detail = current ? details[detailKey(current.index)] ?? null : null
  const previousDetail = previous ? details[detailKey(previous.index)] ?? null : null

  // 打开详情时读取本条和对比用的上一条；读过的缓存起来，前后切换不再重复请求。
  const wanted = [current, previous].filter((item): item is TraceSummary => item !== null)
    .map(item => item.index).filter(index => !details[detailKey(index)]).join(',')
  useEffect(() => {
    if (!api || !sessionId || !wanted) return
    const controller = new AbortController()
    const indexes = wanted.split(',').map(Number)
    void Promise.all(indexes.map(index => api.getTrace(sessionId, index, controller.signal))).then(loaded => {
      if (controller.signal.aborted) return
      setDetails(cache => Object.fromEntries([...Object.entries(cache),
        ...loaded.map(item => [`${sessionId}:${item.index}`, item] as const)]))
      setDetailError('')
    }, reason => {
      if (controller.signal.aborted || (reason as Error)?.name === 'AbortError') return
      setDetailError((reason as { status?: number })?.status === 404 ? '这条记录已被清理（可能超过保留上限或对话被修改）' : String((reason as Error)?.message ?? reason))
    })
    return () => controller.abort()
  }, [api, sessionId, wanted])

  const diff = useMemo(() => detail && (!previous || previousDetail)
    ? diffMessages(previousDetail?.messages ?? null, detail.messages) : null, [detail, previous, previousDetail])
  const turns = useMemo(() => groupByTurn(items), [items])
  const totals = useMemo(() => sumTraces(items), [items])
  const position = current ? items.indexOf(current) : -1

  const select = useCallback((index: number | null) => {
    setDetailError('')
    setSelection(index === null ? null : { sessionId, index })
  }, [sessionId])
  const step = useCallback((offset: number) => {
    const target = position >= 0 ? items[position + offset] : undefined
    if (target) select(target.index)
  }, [items, position, select])

  return {
    items, turns, totals, error: currentList?.error ?? '', loading: !currentList,
    selected: current, previous, detail, previousDetail, diff, detailError,
    hasPrevious: position > 0, hasNext: position >= 0 && position < items.length - 1,
    select, close: useCallback(() => select(null), [select]),
    showPrevious: useCallback(() => step(-1), [step]), showNext: useCallback(() => step(1), [step]),
  }
}

export type TraceViewModel = ReturnType<typeof useTraces>
