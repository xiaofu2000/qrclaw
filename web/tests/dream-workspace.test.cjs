const { test } = require('node:test')
const assert = require('node:assert/strict')
const { loadModule, hookRuntime, deferred } = require('./helpers/load.cjs')

const failure = (status, message) => Object.assign(new Error(message), { status })
const summary = dream => ({ ...dream, session_count: dream.sessions.length })
const preflightOk = { level: 'ok', messages: [], store: { pages: 21, bytes: 108883, tokens: 38000 },
  limits: { warn_pages: 60, warn_bytes: 307200, max_tokens: 194000, context_tokens: 485000 }, sessions: { count: 2, tokens: 52000 }, estimate: { input_tokens: 930000 } }

/**
 * 假的做梦接口：按路径和方法分发，记录每次请求，状态可以在测试里直接改。
 * fake.preflight 是预检结果，preflightError / startError 让预检或发起失败，gate 让预检先挂着不回；signals 记下每次预检的取消信号。
 */
function server() {
  const dreams = {}, steps = {}, pages = {}, calls = [], signals = []
  const candidates = [
    { id: 's1', title: '注释语言', updated_at: '2026-11-27T10:00:00', message_count: 4, selected: true },
    { id: 's2', title: '部署方式', updated_at: '2026-11-26T10:00:00', message_count: 2, selected: true },
    { id: 's3', title: '很久以前', updated_at: '2026-10-01T10:00:00', message_count: 3, selected: false },
  ]
  const active = () => Object.values(dreams).find(d => ['pending', 'running'].includes(d.status))
  const make = (id, ids, extra = {}) => (dreams[id] = {
    id, status: 'running', stage: 'prepare', instructions: '', created_at: '2026-11-28T10:00:00', ended_at: null, applied_at: null, archived_at: null,
    usage: { input_tokens: 0, output_tokens: 0 }, error: null, check: null,
    sessions: ids.map(sid => ({ id: sid, title: sid, status: 'pending', steps: 0, summary: '', error: null })),
    organizer: { status: 'pending', steps: 0, summary: '', error: null }, ...extra,
  })
  async function request(path, init = {}) {
    const method = init.method || 'GET', body = init.body ? JSON.parse(init.body) : undefined
    calls.push([method, path, body])
    const [route, query = ''] = path.split('?')
    assert.ok(route.startsWith('/v1/wiki/dreams'), `只请求做梦接口：${path}`)
    const parts = route.slice('/v1/wiki/dreams'.length).split('/').filter(Boolean).map(decodeURIComponent)
    if (!parts.length && method === 'POST') {
      if (active()) throw failure(409, '已有一次记忆整理正在进行')
      if (fake.startError) throw fake.startError
      return structuredClone(make('drm_new', body.session_ids, { instructions: body.instructions }))
    }
    if (!parts.length) return { items: Object.values(dreams).filter(d => query.includes('include_archived') || !d.archived_at).map(summary) }
    if (parts[0] === 'candidates') return { items: structuredClone(candidates) }
    if (parts[0] === 'preflight' && method === 'POST') {
      signals.push(init.signal)
      if (fake.gate) await fake.gate.promise
      if (fake.preflightError) throw fake.preflightError
      return structuredClone({ ...fake.preflight, sessions: { count: body.session_ids.length, tokens: 26000 * body.session_ids.length } })
    }
    const dream = dreams[parts[0]]
    if (!dream) throw failure(404, '没有这次记忆整理')
    if (!parts[1]) return structuredClone(dream)
    if (parts[1] === 'steps') { if (!steps[parts[2]]) throw failure(404, '还没有这个 Agent 的过程记录'); return structuredClone(steps[parts[2]]) }
    if (parts[1] === 'pages') return structuredClone(pages[parts[2]] || { name: parts[2], new: null, before: null, current: null })
    if (parts[1] === 'cancel') { if (!active()) throw failure(409, '已经结束'); dream.cancel_requested = true; return structuredClone(dream) }
    if (parts[1] === 'apply-preview') return { changed_since_start: ['整理期间新页'], deleted_since_start: [], check: dream.check }
    if (parts[1] === 'apply') { dream.applied_at = '2026-11-28T11:00:00'; return { restored: ['A', 'B'], kept: ['整理期间新页'], removed: ['旧页'], requeued: [], backup: { id: 'sv_1' } } }
    if (parts[1] === 'archive') { dream.archived_at = '2026-11-28T11:00:00'; return structuredClone(dream) }
    throw failure(404, `未知接口 ${path}`)
  }
  const fake = { dreams, steps, pages, calls, signals, make, client: { request }, preflight: preflightOk, preflightError: null, startError: null, gate: null,
    /** 发出过的预检请求体里的会话。 */
    preflights: () => calls.filter(([method, path]) => method === 'POST' && path === '/v1/wiki/dreams/preflight').map(([, , body]) => body.session_ids) }
  return fake
}

/** 驱动真实 Hook：控制定时器、页面可见性和网络完成时机。 */
function workspace(client, { active = null } = {}) {
  const runtime = hookRuntime(), timers = new Map(), listeners = new Map()
  let timerId = 0, visible = true, changed = 0
  const document = { hidden: false, addEventListener: (type, fn) => listeners.set(type, fn), removeEventListener: (type, fn) => { if (listeners.get(type) === fn) listeners.delete(type) } }
  const { useDreamWorkspace } = loadModule('src/features/memory/dream/useDreamWorkspace.ts', {
    mocks: { react: runtime.react, '../../../lib/api': { jsonBody: (method, body) => ({ method, headers: {}, body: JSON.stringify(body) }) } },
    globals: { document, AbortController, setTimeout: (fn, delay) => { timers.set(++timerId, { fn, delay }); return timerId }, clearTimeout: id => timers.delete(id) },
  })
  const onChanged = () => { changed++ }
  const state = { active }
  const render = () => runtime.render(() => useDreamWorkspace(client, visible, state.active, onChanged))
  render()
  return { render, timers, state, get changed() { return changed },
    async flush() { let view; for (let i = 0; i < 5; i++) { await new Promise(resolve => setImmediate(resolve)); view = render() } return view },
    async poll() { const pending = [...timers.values()]; timers.clear(); pending.forEach(({ fn }) => fn()); return this.flush() },
    hideDocument(hidden) { document.hidden = hidden; listeners.get('visibilitychange')?.() },
    setVisible(value) { visible = value; return render() },
    close: runtime.close,
  }
}

test('打开面板读取候选会话并默认勾选，开始整理后转到进度', async () => {
  const api = server(), hook = workspace(api.client)
  let view = hook.render()
  assert.equal(api.calls.length, 0, '面板没打开时不请求')
  view.openPanel(); view = await hook.flush()
  assert.equal(view.mode, 'new')
  assert.deepEqual(view.picked, ['s1', 's2'])
  assert.ok(view.history)
  view.togglePick('s2'); view = hook.render(); view.togglePick('s3'); view = hook.render()
  view.setInstructions('  重点关注编码风格  '); view = hook.render()
  await view.start(); view = await hook.flush()
  assert.deepEqual(api.calls.find(([method]) => method === 'POST'), ['POST', '/v1/wiki/dreams', { session_ids: ['s1', 's3'], instructions: '重点关注编码风格' }])
  assert.equal(view.mode, 'detail'); assert.equal(view.dreamId, 'drm_new'); assert.equal(view.detail.id, 'drm_new')
  assert.equal(view.instructions, ''); assert.equal(hook.changed, 1, '发起后让记忆页重新读取状态')
  hook.close()
})

test('已有一次在跑时发起返回 409：给出中文提示和查看入口', async () => {
  const api = server(); api.make('drm_running', ['s1'], { stage: 'analyze' })
  const hook = workspace(api.client)
  let view = hook.render(); view.openPanel(); view = await hook.flush()
  await view.start(); view = await hook.flush()
  assert.match(view.error, /已经有一次记忆整理正在进行/)
  assert.equal(view.conflictId, 'drm_running')
  assert.equal(view.mode, 'new')
  view.viewDream(view.conflictId); view = await hook.flush()
  assert.equal(view.mode, 'detail'); assert.equal(view.detail.stage, 'analyze'); assert.equal(view.error, '')
  hook.close()
})

test('打开面板时有正在进行的整理就直接查看它；运行中每 2 秒刷新，跑完停止', async () => {
  const api = server(), dream = api.make('drm_running', ['s1', 's2'])
  const hook = workspace(api.client, { active: summary(dream) })
  let view = hook.render(); view.openPanel(); view = await hook.flush()
  assert.equal(view.mode, 'detail'); assert.equal(view.detail.stage, 'prepare')
  assert.deepEqual([...hook.timers.values()].map(t => t.delay), [2000])
  dream.stage = 'analyze'; dream.sessions[0].status = 'running'; dream.sessions[0].steps = 3
  view = await hook.poll()
  assert.equal(view.detail.stage, 'analyze'); assert.equal(view.detail.sessions[0].steps, 3)
  assert.equal(hook.timers.size, 1)
  Object.assign(dream, { status: 'completed', stage: 'done', check: { added: [], removed: [], changed: [], merged: {}, problems: [] } })
  const changed = hook.changed
  view = await hook.poll()
  assert.equal(view.detail.status, 'completed'); assert.equal(hook.timers.size, 0, '跑完不再轮询')
  assert.equal(hook.changed, changed + 1, '跑完让记忆页刷新状态')
  hook.close()
})

test('页面隐藏、离开记忆页或收起面板时停止轮询，恢复后只读取', async () => {
  const api = server(), dream = api.make('drm_running', ['s1'])
  const hook = workspace(api.client, { active: summary(dream) })
  let view = hook.render(); view.openPanel(); view = await hook.flush()
  assert.equal(hook.timers.size, 1)
  hook.hideDocument(true); assert.equal(hook.timers.size, 0)
  hook.hideDocument(false); await hook.flush(); assert.equal(hook.timers.size, 1)
  hook.setVisible(false); assert.equal(hook.timers.size, 0)
  view = hook.setVisible(true); await hook.flush(); assert.equal(hook.timers.size, 1)
  view = hook.render(); view.closePanel(); hook.render(); assert.equal(hook.timers.size, 0)
  assert.ok(api.calls.every(([method]) => method === 'GET'), '轮询不发写请求')
  hook.close()
})

test('过程回看：Agent 还没开始时 404 显示为「还没开始」，开始后自动刷新出步骤', async () => {
  const api = server(), dream = api.make('drm_running', ['s1', 's2'], { stage: 'analyze' })
  const hook = workspace(api.client, { active: summary(dream) })
  let view = hook.render(); view.openPanel(); view = await hook.flush()
  view.openAgent('analyzer-02'); view = hook.render()
  assert.equal(view.stepsState, 'loading')
  view = await hook.flush()
  assert.equal(view.agent, 'analyzer-02'); assert.equal(view.stepsState, 'missing'); assert.equal(view.steps, null)
  assert.equal(view.error, '', '404 不算出错')
  assert.ok(api.calls.some(([, path]) => path === '/v1/wiki/dreams/drm_running/steps/analyzer-02'))
  api.steps['analyzer-02'] = { role: 'dream_analyzer', task: '任务', status: 'running', system_prompt: '规则',
    steps: [{ index: 1, content: '先读会话', tools: [{ name: 'transcript_read', arguments: {}, result: '…' }], usage: { input_tokens: 100, output_tokens: 9 } }] }
  view = await hook.poll()
  assert.equal(view.stepsState, 'ready'); assert.equal(view.steps.steps[0].usage.input_tokens, 100)
  view.openAgent('analyzer-02'); view = hook.render()
  assert.equal(view.agent, '', '再点一次收起'); assert.equal(view.stepsState, 'idle')
  hook.close()
})

test('切换：先查整理期间原库的改动，确认后带上改动切换并刷新记忆页', async () => {
  const api = server()
  api.make('drm_done', ['s1'], { status: 'completed', stage: 'done', check: { added: ['A'], removed: [], changed: ['B'], merged: {}, problems: [] } })
  const hook = workspace(api.client)
  let view = hook.render(); view.openPanel(); view.viewDream('drm_done'); view = await hook.flush()
  assert.equal(hook.timers.size, 0, '已完成的整理不轮询')
  await view.prepareApply(); view = await hook.flush()
  assert.deepEqual(view.preview.changed_since_start, ['整理期间新页'])
  assert.ok(!api.calls.some(([method, path]) => method === 'POST' && path.endsWith('/apply')), '确认前不切换')
  view.cancelApply(); view = hook.render(); assert.equal(view.preview, null)
  await view.prepareApply(); view = await hook.flush()
  await view.confirmApply(); view = await hook.flush()
  assert.deepEqual(api.calls.find(([method, path]) => method === 'POST' && path.endsWith('/apply')), ['POST', '/v1/wiki/dreams/drm_done/apply', { carry_over: true }])
  assert.equal(view.preview, null)
  assert.match(view.notice, /版本与恢复/)
  assert.equal(hook.changed, 1, '切换后刷新记忆列表')
  assert.ok(view.detail.applied_at)
  hook.close()
})

test('放弃：删除副本后清掉过程回看，原库不动；运行中可以取消', async () => {
  const api = server()
  api.make('drm_done', ['s1'], { status: 'completed', stage: 'done', check: { added: [], removed: [], changed: ['B'], merged: {}, problems: [] } })
  api.steps.organizer = { role: 'dream_organizer', task: '任务', steps: [] }
  const hook = workspace(api.client)
  let view = hook.render(); view.openPanel(); view.viewDream('drm_done'); view = await hook.flush()
  view.openAgent('organizer'); view.openPage('B'); view = await hook.flush()
  assert.equal(view.stepsState, 'ready'); assert.equal(view.page.name, 'B')
  await view.archive(); view = await hook.flush()
  assert.ok(api.calls.some(([method, path]) => method === 'POST' && path === '/v1/wiki/dreams/drm_done/archive'))
  assert.ok(view.detail.archived_at); assert.equal(view.agent, ''); assert.equal(view.pageName, '')
  assert.match(view.notice, /原记忆库没有任何变化/)

  const running = api.make('drm_running', ['s1'])
  view.viewDream(running.id); view = await hook.flush()
  await view.cancel(); view = await hook.flush()
  assert.ok(api.calls.some(([method, path]) => method === 'POST' && path === '/v1/wiki/dreams/drm_running/cancel'))
  assert.equal(view.detail.cancel_requested, true); assert.match(view.notice, /下一步开始前停下/)
  hook.close()
})

test('历史：能列出以前的整理并切换显示已放弃的', async () => {
  const api = server()
  api.make('drm_old', ['s1'], { status: 'completed', stage: 'done', archived_at: '2026-11-20T10:00:00' })
  api.make('drm_failed', ['s1'], { status: 'failed', stage: 'organize', error: '整理员运行失败' })
  const hook = workspace(api.client)
  let view = hook.render(); view.openPanel(); view.showHistory(); view = await hook.flush()
  assert.deepEqual(view.history.map(item => item.id), ['drm_failed'])
  view.setShowArchived(true); view = await hook.flush()
  assert.deepEqual(view.history.map(item => item.id).sort(), ['drm_failed', 'drm_old'])
  assert.ok(api.calls.some(([, path]) => path === '/v1/wiki/dreams?include_archived=true'))
  view.viewDream('drm_failed'); view = await hook.flush()
  assert.equal(view.detail.error, '整理员运行失败'); assert.equal(hook.timers.size, 0)
  hook.close()
})

test('写操作只发一次：连点开始整理不会重复发起', async () => {
  const api = server(), hook = workspace(api.client)
  let view = hook.render(); view.openPanel(); view = await hook.flush()
  await Promise.all([view.start(), view.start()]); await hook.flush()
  assert.equal(api.calls.filter(([method]) => method === 'POST').length, 1)
  hook.close()
})

test('发起页：候选会话读到后稍等再预检，勾选变化重新读，连续勾选只发最后一次', async () => {
  const api = server(), hook = workspace(api.client)
  let view = hook.render(); view.openPanel(); view = await hook.flush()
  assert.equal(view.preflight, null); assert.equal(view.preflightLoading, true, '还没回来时显示正在检查')
  assert.deepEqual([...hook.timers.values()].map(t => t.delay), [300])
  assert.deepEqual(api.preflights(), [], '先等一下再读')
  view = await hook.poll()
  assert.deepEqual(api.preflights(), [['s1', 's2']])
  assert.equal(view.preflight.level, 'ok'); assert.equal(view.preflight.estimate.input_tokens, 930000); assert.equal(view.preflightLoading, false)

  view.togglePick('s2'); view = hook.render(); view.togglePick('s3'); view = hook.render(); view.pickAll(true); view = hook.render()
  assert.equal(hook.timers.size, 1, '连续勾选只留最后一次')
  assert.equal(view.preflightLoading, true); assert.equal(view.preflight.sessions.count, 2, '新结果回来前先留着旧结果')
  view = await hook.poll()
  assert.deepEqual(api.preflights(), [['s1', 's2'], ['s1', 's2', 's3']])
  assert.equal(view.preflight.sessions.count, 3); assert.equal(view.preflightLoading, false)
  view.pickAll(false); view = hook.render(); view = await hook.poll()
  assert.deepEqual(api.preflights().at(-1), [], '一个都不勾也照样预检')
  assert.ok(api.calls.every(([method, path]) => method === 'GET' || path === '/v1/wiki/dreams/preflight'), '只读，不发起')
  hook.close()
})

test('预检：勾选变了就取消还没回来的旧请求，旧结果不会覆盖新结果', async () => {
  const api = server(), hook = workspace(api.client)
  let view = hook.render(); view.openPanel(); view = await hook.flush()
  api.gate = deferred()
  view = await hook.poll()
  assert.equal(api.signals.length, 1); assert.equal(api.signals[0].aborted, false)
  view.togglePick('s2'); view = hook.render()
  assert.equal(api.signals[0].aborted, true, '旧请求被取消')
  const gate = api.gate; api.gate = null; gate.resolve(); view = await hook.flush()
  assert.equal(view.preflight, null, '被取消的旧结果不采用'); assert.equal(view.preflightLoading, true)
  view = await hook.poll()
  assert.deepEqual(api.preflights().at(-1), ['s1']); assert.equal(view.preflight.sessions.count, 1); assert.equal(view.preflightLoading, false)
  hook.close()
})

test('预检读不到时不挡发起：不显示报错，结果置空，照样可以开始整理', async () => {
  const api = server(); api.preflightError = failure(500, '服务器出错')
  const hook = workspace(api.client)
  let view = hook.render(); view.openPanel(); view = await hook.flush(); view = await hook.poll()
  assert.equal(view.preflight, null); assert.equal(view.preflightLoading, false); assert.equal(view.error, '', '预检失败不显示报错横幅')
  api.preflightError = failure(400, '没有这个会话：s9')
  view.togglePick('s2'); view = hook.render(); view = await hook.poll()
  assert.equal(view.preflight, null); assert.equal(view.error, '')
  await view.start(); view = await hook.flush()
  assert.ok(api.calls.some(([method, path]) => method === 'POST' && path === '/v1/wiki/dreams'))
  assert.equal(view.mode, 'detail')
  hook.close()
})

test('发起返回 400（记忆库太大）时显示后端给的中文原因，留在发起页', async () => {
  const api = server(); api.startError = failure(400, '记忆库太大（约 25 万 token，上限约 19.4 万），请先清理或合并一些页面')
  const hook = workspace(api.client)
  let view = hook.render(); view.openPanel(); view = await hook.flush(); view = await hook.poll()
  await view.start(); view = await hook.flush()
  assert.equal(view.error, '记忆库太大（约 25 万 token，上限约 19.4 万），请先清理或合并一些页面')
  assert.equal(view.mode, 'new'); assert.equal(view.conflictId, ''); assert.equal(view.mutating, false)
  hook.close()
})

test('发起成功、离开发起页时清掉预检结果，回到发起页重新读', async () => {
  const api = server(), hook = workspace(api.client)
  let view = hook.render(); view.openPanel(); view = await hook.flush(); view = await hook.poll()
  assert.ok(view.preflight)
  view.showHistory(); view = await hook.flush()
  assert.equal(view.preflight, null); assert.equal(view.preflightLoading, false)
  assert.equal(hook.timers.size, 0, '离开发起页不再预检')
  view.showNew(); view = await hook.flush()
  assert.equal(view.preflightLoading, true)
  view = await hook.poll()
  assert.equal(api.preflights().length, 2); assert.ok(view.preflight)
  await view.start(); view = await hook.flush()
  assert.equal(view.mode, 'detail'); assert.equal(view.preflight, null); assert.equal(view.preflightLoading, false)
  hook.close()
})
