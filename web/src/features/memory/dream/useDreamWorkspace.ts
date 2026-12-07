import { useEffect, useMemo, useRef, useState } from 'react'
import { createDreamApi, type DreamApiClient } from './dreamApi'
import { isActive } from './dreamText'
import type { DreamApplyPreview, DreamCandidate, DreamDetail, DreamPage, DreamPreflight, DreamSteps, DreamSummary } from './types'

/** new：发起新的整理；detail：查看某一次整理；history：以前的整理任务。 */
export type DreamMode = 'new' | 'detail' | 'history'
/** 过程记录的读取状态；missing 表示这个 Agent 还没开始（接口 404），不是出错。 */
export type StepsState = 'idle' | 'loading' | 'missing' | 'ready'
type Failure = Error & { status?: number; name?: string }
const POLL_MS = 2000
/** 勾选变化后等这么久再预检，连续勾选只发最后一次。 */
const PREFLIGHT_DELAY_MS = 300
const isAbort = (failure: unknown) => (failure as Failure)?.name === 'AbortError'
const message = (failure: unknown) => String((failure as Failure)?.message ?? failure)

/**
 * 记忆整理 ViewModel：发起、轮询进度、过程回看、结果对比、切换与放弃都在这里，面板只负责展示。
 * active 是 /status 返回的当前活跃整理（记忆页本来就在 2 秒轮询它）；onChanged 在发起、取消、切换、放弃和跑完之后调用，
 * 让记忆页重新读取列表和 /status（切换后列表就是新库）。
 * 进度同样用 2 秒轮询：只在面板打开、页面可见、正在查看的那次整理还在进行时续查。
 */
export function useDreamWorkspace(client: DreamApiClient, visible: boolean, active: DreamSummary | null = null, onChanged: () => void = () => {}) {
  const api = useMemo(() => createDreamApi(client), [client])
  const [open, setOpen] = useState(false)
  const [mode, setMode] = useState<DreamMode>('new')
  const [candidates, setCandidates] = useState<DreamCandidate[] | null>(null)
  const [picked, setPicked] = useState<string[]>([])
  /** 预检结果连同它对应的勾选（key）；result 为 null 表示没读到。勾选变了、新结果没回来之前先留着旧结果，页面不跳。 */
  const [preflight, setPreflight] = useState<{ key: string; result: DreamPreflight | null } | null>(null)
  const [instructions, setInstructions] = useState('')
  const [history, setHistory] = useState<DreamSummary[] | null>(null)
  const [showArchived, setShowArchived] = useState(false)
  const [dreamId, setDreamId] = useState('')
  const [detail, setDetail] = useState<DreamDetail | null>(null)
  const [agent, setAgent] = useState('')
  const [steps, setSteps] = useState<DreamSteps | null>(null)
  const [stepsState, setStepsState] = useState<StepsState>('idle')
  const [pageName, setPageName] = useState('')
  const [page, setPage] = useState<DreamPage | null>(null)
  const [preview, setPreview] = useState<DreamApplyPreview | null>(null)
  const [conflictId, setConflictId] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [mutating, setMutating] = useState(false)
  const [pollKey, setPollKey] = useState(0)
  const [listKey, setListKey] = useState(0)
  const [candidateKey, setCandidateKey] = useState(0)
  const busy = useRef(false)
  const wasActive = useRef(false)
  const onChangedRef = useRef(onChanged)
  onChangedRef.current = onChanged
  const live = visible && open
  const pickedKey = picked.join('\n')
  const candidatesReady = candidates !== null

  /** 以前的整理任务；打开面板、切换或放弃之后重新读取。 */
  useEffect(() => {
    if (!live) return
    const controller = new AbortController()
    api.list(showArchived, controller.signal).then(result => setHistory(result.items), failure => { if (!isAbort(failure)) setError(message(failure)) })
    return () => controller.abort()
  }, [api, live, showArchived, listKey])

  /** 进入「发起」时读取候选会话，默认勾选后端标记的 selected。 */
  useEffect(() => {
    if (!live || mode !== 'new') return
    const controller = new AbortController()
    api.candidates(controller.signal).then(result => {
      setCandidates(result.items)
      setPicked(result.items.filter(item => item.selected).map(item => item.id))
    }, failure => { if (!isAbort(failure)) setError(message(failure)) })
    return () => controller.abort()
  }, [api, live, mode, candidateKey])

  /** 发起页的预检：候选会话读到后、勾选变化后稍等一下再读，旧请求和没到时间的请求都取消；读不到只是不显示预估，不挡发起。 */
  useEffect(() => {
    if (!live || mode !== 'new' || !candidatesReady) return
    const controller = new AbortController()
    const timer = setTimeout(() => {
      api.preflight(pickedKey ? pickedKey.split('\n') : [], controller.signal).then(
        result => { if (!controller.signal.aborted) setPreflight({ key: pickedKey, result }) },
        failure => { if (!isAbort(failure) && !controller.signal.aborted) setPreflight({ key: pickedKey, result: null }) })
    }, PREFLIGHT_DELAY_MS)
    return () => { clearTimeout(timer); controller.abort() }
  }, [api, live, mode, candidatesReady, pickedKey])
  const preflightLoading = live && mode === 'new' && preflight?.key !== pickedKey

  /** 正在查看的整理：读详情和打开的那个 Agent 的过程记录；还在进行就每 2 秒续查，页面隐藏或离开时停止。 */
  useEffect(() => {
    if (!live || mode !== 'detail' || !dreamId) return
    let disposed = false
    let timer: ReturnType<typeof setTimeout> | undefined
    let controller: AbortController | undefined
    async function load() {
      if (disposed || document.hidden) return
      if (timer) clearTimeout(timer)
      controller?.abort()
      controller = new AbortController()
      const [detailResult, stepsResult] = await Promise.allSettled([
        api.get(dreamId, controller.signal), agent ? api.steps(dreamId, agent, controller.signal) : Promise.resolve(null),
      ])
      if (disposed || document.hidden) return
      if (detailResult.status === 'fulfilled') setDetail(detailResult.value)
      else if (!isAbort(detailResult.reason)) setError(message(detailResult.reason))
      if (agent) {
        if (stepsResult.status === 'fulfilled') { setSteps(stepsResult.value); setStepsState('ready') }
        else if ((stepsResult.reason as Failure)?.status === 404) { setSteps(null); setStepsState('missing') }
        else if (!isAbort(stepsResult.reason)) setError(message(stepsResult.reason))
      }
      const running = detailResult.status === 'fulfilled' && isActive(detailResult.value)
      // 刚跑完：历史列表里的状态也要更新。
      if (wasActive.current && detailResult.status === 'fulfilled' && !running) { setListKey(value => value + 1); onChangedRef.current() }
      if (detailResult.status === 'fulfilled') wasActive.current = running
      if (running) timer = setTimeout(() => void load(), POLL_MS)
    }
    function visibilityChanged() {
      if (document.hidden) { if (timer) clearTimeout(timer); controller?.abort() }
      else void load()
    }
    document.addEventListener('visibilitychange', visibilityChanged)
    void load()
    return () => {
      disposed = true
      if (timer) clearTimeout(timer)
      controller?.abort()
      document.removeEventListener('visibilitychange', visibilityChanged)
    }
  }, [api, live, mode, dreamId, agent, pollKey])

  /** 点开某一页时读取新旧内容，只读一次。 */
  useEffect(() => {
    if (!live || !dreamId || !pageName) return
    const controller = new AbortController()
    api.page(dreamId, pageName, controller.signal).then(setPage, failure => { if (!isAbort(failure)) setError(message(failure)) })
    return () => controller.abort()
  }, [api, live, dreamId, pageName])

  /** 打开面板：有正在进行的整理就直接看它的进度。 */
  function openPanel() {
    setOpen(true)
    if (active && isActive(active)) viewDream(active.id)
  }
  function closePanel() { setOpen(false); setPreview(null); setPreflight(null) }
  function showNew() { setMode('new'); setError(''); setNotice(''); setConflictId(''); setCandidateKey(value => value + 1) }
  function showHistory() { setMode('history'); setError(''); setPreflight(null); setListKey(value => value + 1) }
  /** 查看某一次整理；换了一次就清掉上一次的过程和页面对比。 */
  function viewDream(id: string) {
    setMode('detail')
    setError('')
    setConflictId('')
    setPreview(null)
    setPreflight(null)
    if (id !== dreamId) {
      wasActive.current = false
      setDreamId(id); setDetail(null); setAgent(''); setSteps(null); setStepsState('idle'); setPageName(''); setPage(null)
    } else setPollKey(value => value + 1)
  }
  /** 回看某个分析员或整理员的过程；再点一次同一个就收起。 */
  function openAgent(name: string) {
    if (name === agent) { setAgent(''); setSteps(null); setStepsState('idle'); return }
    setAgent(name); setSteps(null); setStepsState('loading')
  }
  function closeAgent() { setAgent(''); setSteps(null); setStepsState('idle') }
  function openPage(name: string) { if (name !== pageName) { setPageName(name); setPage(null) } }
  function closePage() { setPageName(''); setPage(null) }

  function togglePick(id: string) { setPicked(value => value.includes(id) ? value.filter(item => item !== id) : [...value, id]) }
  function pickAll(all: boolean) { setPicked(all ? (candidates || []).map(item => item.id) : []) }

  /** 写操作只执行一次，失败不自动重试；onConflict 处理 409。 */
  async function mutate(action: () => Promise<void>, onConflict?: () => Promise<void> | void) {
    if (busy.current) return
    busy.current = true
    setMutating(true); setError(''); setNotice('')
    try { await action() }
    catch (failure) {
      if ((failure as Failure).status === 409 && onConflict) await onConflict()
      else setError(message(failure) || '操作失败，请稍后重试')
    } finally {
      busy.current = false
      setMutating(false)
    }
  }

  /** 发起整理；已经有一次在跑时（409）提示原因，并给出去查看那一次的入口；记忆库太大（400）时显示后端给的原因。 */
  function start() {
    return mutate(async () => {
      const started = await api.start(picked, instructions.trim())
      setInstructions('')
      viewDream(started.id)
      setDetail(started)
      setListKey(value => value + 1)
      onChanged()
    }, async () => {
      setError('已经有一次记忆整理正在进行，同一时间只能跑一次。请等它结束，或打开它先取消。')
      const running = active && isActive(active) ? active : (await api.list().catch(() => ({ items: [] as DreamSummary[] }))).items.find(isActive)
      setConflictId(running?.id || '')
      setListKey(value => value + 1)
    })
  }
  /** 请求取消：正在跑的 Agent 在下一步开始前停下。 */
  function cancel() {
    const id = dreamId
    return mutate(async () => {
      setDetail(await api.cancel(id))
      setNotice('已请求取消：正在运行的 Agent 会在下一步开始前停下。')
      setPollKey(value => value + 1)
      onChanged()
    }, () => { setError('这次记忆整理已经结束，不能取消。'); setPollKey(value => value + 1) })
  }
  /** 切换前先查整理期间原库有没有被改过，结果显示在确认框里。 */
  function prepareApply() {
    const id = dreamId
    return mutate(async () => setPreview(await api.applyPreview(id)), () => { setError('这次整理现在不能切换（可能还没完成，或已经切换/放弃过）。'); setPollKey(value => value + 1) })
  }
  function cancelApply() { setPreview(null) }
  /** 切换到新库：服务端会先自动保存整库版本，所以可以在「版本与恢复」里整体退回。 */
  function confirmApply() {
    const id = dreamId
    return mutate(async () => {
      const result = await api.apply(id)
      setPreview(null)
      setNotice(`已切换到新库：写入 ${result.restored.length} 个页面，保留原样 ${result.kept.length} 个，移除 ${result.removed.length} 个。`
        + '切换前的记忆库已自动保存为「记忆整理前自动保存」，不满意可以在「版本与恢复」里整体退回。')
      onChanged()
      setPollKey(value => value + 1)
      setListKey(value => value + 1)
    }, () => { setPreview(null); setError('这次整理现在不能切换（可能已经切换或放弃过）。'); setPollKey(value => value + 1) })
  }
  /** 放弃：删除副本和过程记录，原记忆库不受影响。 */
  function archive() {
    const id = dreamId
    return mutate(async () => {
      setDetail(await api.archive(id))
      setPreview(null); setAgent(''); setSteps(null); setStepsState('idle'); setPageName(''); setPage(null)
      setNotice('已放弃这次整理：副本和过程记录已删除，原记忆库没有任何变化。')
      setListKey(value => value + 1)
      onChanged()
    }, () => { setError('记忆整理还在进行，请先取消再放弃。'); setPollKey(value => value + 1) })
  }

  return { open, openPanel, closePanel, mode, showNew, showHistory, viewDream, active,
    candidates, picked, togglePick, pickAll, instructions, setInstructions, start, conflictId,
    preflight: preflight?.result ?? null, preflightLoading,
    history, showArchived, setShowArchived, dreamId, detail, agent, openAgent, closeAgent, steps, stepsState,
    pageName, page, openPage, closePage, preview, prepareApply, cancelApply, confirmApply, archive, cancel,
    error, notice, mutating }
}
export type DreamWorkspace = ReturnType<typeof useDreamWorkspace>
