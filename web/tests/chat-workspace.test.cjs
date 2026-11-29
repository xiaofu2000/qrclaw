const { test } = require('node:test')
const assert = require('node:assert/strict')
const { loadModule, hookRuntime, deferred } = require('./helpers/load.cjs')

const session = id => ({ id, title: id, history_version: 0, message_count: 0, updated_at: '', messages: [], events: [], total_tokens: 0, run_status: 'idle', run_error: null })

// Run the real hook with deterministic effects and manually controlled network completion.
function workspace(api, preferences = new Map()) {
  const runtime = hookRuntime()
  const timers = new Map()
  let timerId = 0, current
  const { useChatWorkspace } = loadModule('src/features/chat/useChatWorkspace.ts', {
    mocks: { react: runtime.react },
    globals: {
      setTimeout: fn => { timers.set(++timerId, fn); return timerId },
      clearTimeout: id => timers.delete(id),
      AbortController,
      localStorage: { getItem: key => preferences.get(key) ?? null, setItem: (key, value) => preferences.set(key, value) },
    },
  })
  function render() {
    current = runtime.render(() => useChatWorkspace(api))
    return current
  }
  render()
  return {
    render,
    async flush() {
      await new Promise(resolve => setImmediate(resolve))
      render()
      await new Promise(resolve => setImmediate(resolve))
      return render()
    },
    async poll() {
      const pending = [...timers.values()]
      timers.clear()
      pending.forEach(fn => fn())
      return this.flush()
    },
    close: runtime.close,
  }
}

test('Plan 默认关闭，选择保留并用于发送和编辑重跑', async () => {
  const api = client(), preferences = new Map(), modes = []
  api.sessions.A.messages = [{ role: 'user', uuid: 'last', content: '原问题' }]
  api.chatStream = async (_id, _content, _delta, _ready, editId, enabled) => modes.push([editId, enabled])
  let hook = workspace(api, preferences), view = await hook.flush()
  assert.equal(view.planEnabled, false)
  view.togglePlan()
  view = hook.render()
  await view.editLatestMessage('last', '修改问题')
  assert.deepEqual(modes[0], ['last', true])
  hook.close()
  hook = workspace(api, preferences)
  view = await hook.flush()
  assert.equal(view.planEnabled, true)
  view.togglePlan()
  view = hook.render()
  await view.send('直接执行')
  assert.deepEqual(modes[1], [undefined, false])
  hook.close()
})

test('上下文显示使用后端的 485k 窗口和 90% 压缩阈值', async () => {
  const api = client()
  api.sessions.A = { ...api.sessions.A, context_tokens: 350000, context_limit: 485000, compression_threshold: 436500 }
  const hook = workspace(api)
  const view = await hook.flush()
  assert.equal(view.contextUsage.label, '350,000 / 485,000')
  assert.equal(view.contextUsage.percent, 72.2)
  assert.match(view.contextUsage.description, /超过 436,500 tokens 时尝试压缩/)
  assert.equal(view.compressing, false)
  hook.close()
})

test('压缩进度实时显示，较短的新历史不会被旧查询覆盖', async () => {
  const api = client(), pending = deferred(), process = deferred()
  api.sessions.A = { ...api.sessions.A, context_tokens: 8000, context_limit: 10000, compression_threshold: 6000,
    messages: [{ role: 'user', content: '旧消息' }, { role: 'assistant', content: '旧回复' }, { role: 'user', content: '上轮任务' }] }
  const stale = structuredClone(api.sessions.A)
  let pushEvent, pushText
  api.chatStream = (_id, _content, onDelta, onReady) => { pushText = onDelta; onReady(); return pending.promise }
  api.streamEvents = (_id, _after, onEvent) => { pushEvent = onEvent; return process.promise }
  const hook = workspace(api)
  let view = await hook.flush()
  const sending = view.send('新任务')
  pushEvent(0, { kind: 'compression', title: '上下文压缩中', meta: { state: 'started', before_tokens: 8000 } })
  view = hook.render()
  assert.equal(view.compressing, true)
  assert.match(view.compressionNotice.message, /正在压缩/)
  const complete = { kind: 'compression', title: '上下文压缩完成', meta: {
    state: 'completed', before_tokens: 8000, after_tokens: 2000, after_message_count: 2, history_version: 1 } }
  api.sessions.A = { ...api.sessions.A, history_version: 1, context_tokens: 2000, run_status: 'running',
    messages: [{ role: 'assistant', content: '[SUMMARY] 历史摘要' }, { role: 'user', content: '新任务' }],
    events: [{ kind: 'compression', title: '上下文压缩中', meta: { state: 'started' } }, complete] }
  pushEvent(1, complete)
  view = await hook.flush()
  assert.equal(view.compressing, false)
  assert.equal(view.messages.length, 2)
  assert.equal(view.contextUsage.percent, 20)
  assert.match(view.compressionNotice.message, /8,000 → 2,000/)
  pushText('新回复')
  api.sessions.A = { ...api.sessions.A, messages: [...api.sessions.A.messages, { role: 'assistant', content: '新回复' }] }
  pushEvent(2, { kind: 'message_saved', title: '消息已保存' })
  view = await hook.flush()
  assert.equal(view.streaming, '')
  assert.equal(view.messages.at(-1).content, '新回复')
  api.sessions.A = stale
  view = await hook.poll()
  assert.equal(view.session.history_version, 1)
  assert.equal(view.messages.at(-1).content, '新回复')
  api.sessions.A = { ...view.session, run_status: 'idle' }
  pending.resolve()
  process.resolve()
  await sending
  hook.close()
})

test('上下文用量按会话切换，刷新后还原压缩提示', async () => {
  const api = client()
  api.sessions.A = { ...api.sessions.A, context_tokens: 2000, context_limit: 10000, compression_threshold: 6000,
    events: [{ kind: 'compression', title: '上下文压缩完成', meta: { state: 'completed', before_tokens: 8000, after_tokens: 2000 } }] }
  api.sessions.B = { ...api.sessions.B, context_tokens: 500, context_limit: 10000, compression_threshold: 6000 }
  let hook = workspace(api), view = await hook.flush()
  assert.equal(view.contextUsage.percent, 20)
  assert.match(view.compressionNotice.message, /上下文已压缩/)
  await view.loadConversation('B')
  view = hook.render()
  assert.equal(view.contextUsage.percent, 5)
  assert.equal(view.compressionNotice, null)
  hook.close()
  hook = workspace(api)
  view = await hook.flush()
  assert.match(view.compressionNotice.message, /上下文已压缩/)
  hook.close()
})

test('过程流跳过内部事件时，状态读取允许不连续的事件序号', async () => {
  const api = client(), pending = deferred(), events = deferred()
  let push
  api.chatStream = (_id, _content, _delta, onReady) => { onReady(); return pending.promise }
  api.streamEvents = (_id, _after, onEvent) => { push = onEvent; return events.promise }
  const hook = workspace(api)
  let view = await hook.flush()
  const sending = view.send('执行计划')
  push(3, { kind: 'context_usage', title: '上下文用量', meta: { tokens: 100, limit: 10000, compression_threshold: 6000 } })
  view = hook.render()
  assert.equal(view.contextUsage.percent, 1)
  push(5, { kind: 'tool_status', title: '工具开始', content: 'read_file' })
  view = hook.render()
  assert.equal(view.compressionNotice, null)
  assert.equal(view.session.events[5].title, '工具开始')
  pending.resolve()
  events.resolve()
  await sending
  hook.close()
})
function client() {
  const sessions = { A: session('A'), B: session('B') }
  return {
    sessions,
    health: async () => ({}),
    listSessions: async () => Object.values(sessions),
    getSession: async id => sessions[id],
    createSession: async () => sessions.B,
    renameSession: async (id, title) => { sessions[id] = { ...sessions[id], title }; return sessions[id] },
    deleteSession: async id => { delete sessions[id] },
    deleteLatestUserMessage: async (id, messageId) => {
      const current = sessions[id]
      const index = current.messages.findLastIndex(message => message.uuid === messageId)
      sessions[id] = { ...current, history_version: current.history_version + 1, messages: current.messages.slice(0, index), events: [] }
      return sessions[id]
    },
    chatStream: async () => '',
    streamEvents: async () => {},
  }
}

test('A completing cannot clear B running state or B draft', async () => {
  const api = client(), a = deferred(), b = deferred()
  api.chatStream = id => (id === 'A' ? a : b).promise
  const hook = workspace(api)
  let view = await hook.flush()
  const sendingA = view.send('task A')
  view = hook.render()
  view.setDraft('next A')
  await view.newConversation()
  view = hook.render()
  assert.equal(view.activeId, 'B')
  assert.equal(view.running, false)
  const sendingB = view.send('task B')
  view = hook.render()
  view.setDraft('next B')
  a.resolve('done A')
  await sendingA
  view = await hook.flush()
  assert.equal(view.activeId, 'B')
  assert.equal(view.running, true)
  assert.equal(view.draft, 'next B')
  assert.equal(view.runningIds.has('A'), false)
  await view.loadConversation('A')
  view = hook.render()
  assert.equal(view.running, false)
  assert.equal(view.draft, 'next A')
  b.resolve('done B')
  await sendingB
  hook.close()
})

test('rapid sends in one session execute once', async () => {
  const api = client(), pending = deferred()
  let calls = 0
  api.chatStream = () => { calls++; return pending.promise }
  const hook = workspace(api), view = await hook.flush()
  const first = view.send('hello')
  await view.send('duplicate')
  assert.equal(calls, 1)
  pending.resolve('ok')
  await first
  hook.close()
})

test('failed request preserves a newer draft and allows retry', async () => {
  const api = client(), pending = deferred()
  api.chatStream = () => pending.promise
  const hook = workspace(api)
  let view = await hook.flush()
  const sending = view.send('old draft')
  view = hook.render()
  view.setDraft('new draft')
  pending.reject(new Error('offline'))
  await sending
  view = hook.render()
  assert.equal(view.draft, 'new draft')
  assert.equal(view.running, false)
  assert.match(view.error, /offline/)
  hook.close()
})

test('completed task with failed result read refreshes without resending', async () => {
  const api = client()
  let calls = 0
  const hook = workspace(api)
  let view = await hook.flush()
  api.chatStream = async () => { calls++; api.getSession = async () => { throw new Error('read failed') } }
  await view.send('execute once')
  view = hook.render()
  assert.match(view.error, /任务已完成/)
  assert.equal(view.draft, '')
  api.getSession = async id => api.sessions[id]
  await view.refresh()
  view = hook.render()
  assert.equal(view.error, '')
  assert.equal(calls, 1)
  hook.close()
})

test('late session load updates its own cache without switching selection', async () => {
  const api = client(), pending = deferred(), hook = workspace(api)
  let view = await hook.flush()
  api.getSession = id => id === 'A' ? pending.promise : Promise.resolve(api.sessions[id])
  const loadingA = view.loadConversation('A')
  await view.loadConversation('B')
  pending.resolve(api.sessions.A)
  await loadingA
  view = hook.render()
  assert.equal(view.activeId, 'B')
  assert.equal(view.session.id, 'B')
  assert.equal(view.loading, false)
  hook.close()
})

test('reload restores server running tasks and polling retrieves completion', async () => {
  const api = client()
  api.sessions.A.run_status = 'running'
  api.sessions.B.run_status = 'queued'
  let calls = 0
  api.chatStream = async () => { calls++ }
  const hook = workspace(api)
  let view = await hook.flush()
  assert.equal(view.running, true)
  await view.send('must not repeat')
  assert.equal(calls, 0)
  await view.loadConversation('B')
  view = await hook.flush()
  assert.equal(view.activeId, 'B')
  assert.equal(view.running, true)
  api.sessions.A = { ...api.sessions.A, run_status: 'idle', messages: [{ role: 'assistant', content: 'A done' }] }
  api.sessions.B = { ...api.sessions.B, run_status: 'idle', messages: [{ role: 'assistant', content: 'B done' }] }
  view = await hook.poll()
  assert.equal(view.running, false)
  assert.equal(view.runningIds.size, 0)
  assert.equal(view.messages[0].content, 'B done')
  assert.equal(calls, 0)
  hook.close()
})

test('后端开始执行后不再显示排队，不用等第一条消息保存', async () => {
  const api = client(), task = deferred()
  let backend = 'idle', reads = 0
  api.chatStream = (_id, _content, _delta, onReady) => { backend = 'queued'; onReady(); return task.promise }
  api.streamEvents = () => new Promise(() => {})
  api.listSessions = async () => Object.values(api.sessions).map(item => ({ ...item, run_status: item.id === 'A' ? backend : 'idle' }))
  const hook = workspace(api)
  let view = await hook.flush()
  api.getSession = async id => { reads++; return api.sessions[id] }
  const sending = view.send('慢一点的任务')
  view = await hook.poll()
  assert.equal(view.queued, true, '后端还在排队时照常显示排队')
  backend = 'running'
  view = await hook.poll()
  assert.equal(view.queued, false, '后端开始执行后改为处理中')
  assert.equal(view.running, true)
  assert.equal(view.session.run_status, 'running')
  assert.equal(reads, 0, '只看列表里的状态，不额外读取会话详情')
  backend = 'idle'
  api.sessions.A = { ...api.sessions.A, run_status: 'idle', messages: [{ role: 'user', content: '慢一点的任务' }, { role: 'assistant', content: '好了' }] }
  task.resolve()
  await sending
  view = await hook.flush()
  assert.equal(view.running, false)
  assert.equal(view.session.run_status, 'idle')
  hook.close()
})

test('bootstrap cannot overwrite completion with an older session response', async () => {
  const api = client(), old = deferred()
  let listings = 0
  api.listSessions = async () => [{ ...api.sessions.A, run_status: listings++ ? 'idle' : 'running' }]
  let reads = 0
  api.getSession = () => ++reads === 1 ? old.promise : Promise.resolve({
    ...api.sessions.A, messages: [{ role: 'assistant', content: 'final result' }],
  })
  const hook = workspace(api)
  await hook.flush()
  old.resolve({ ...api.sessions.A, run_status: 'running' })
  const view = await hook.flush()
  assert.equal(view.running, false)
  assert.equal(view.messages[0]?.content, 'final result')
  hook.close()
})

test('流式正文按会话隔离，过程事件按序号去重', async () => {
  const api = client(), a = deferred(), b = deferred()
  api.chatStream = (id, _content, onDelta, onReady) => {
    onReady()
    onDelta(id === 'A' ? '甲' : '乙')
    return (id === 'A' ? a : b).promise
  }
  api.streamEvents = async (_id, _after, onEvent) => {
    const event = { kind: 'tool_status', title: '工具开始', content: 'read_file' }
    onEvent(0, event)
    onEvent(0, event)
  }
  const hook = workspace(api)
  let view = await hook.flush()
  const sendingA = view.send('任务 A')
  view = await hook.flush()
  assert.equal(view.streaming, '甲')
  assert.equal(view.session.events.length, 1)
  await view.newConversation()
  view = hook.render()
  const sendingB = view.send('任务 B')
  view = await hook.flush()
  assert.equal(view.streaming, '乙')
  await view.loadConversation('A')
  view = hook.render()
  assert.equal(view.streaming, '甲')
  a.resolve()
  b.resolve()
  await Promise.all([sendingA, sendingB])
  hook.close()
})

test('流式连接断开后不重发，轮询接回后台完成结果', async () => {
  const api = client()
  let calls = 0
  api.chatStream = async (_id, _content, onDelta, onReady) => {
    calls++
    api.sessions.A.run_status = 'running'
    onReady()
    onDelta('部分')
    throw new Error('连接中断')
  }
  const hook = workspace(api)
  let view = await hook.flush()
  await view.send('只执行一次')
  view = hook.render()
  assert.equal(calls, 1)
  assert.equal(view.running, true)
  assert.equal(view.streaming, '部分')
  api.sessions.A = { ...api.sessions.A, run_status: 'idle', messages: [
    { role: 'user', content: '只执行一次' }, { role: 'assistant', content: '最终结果' },
  ] }
  view = await hook.poll()
  if (view.running) view = await hook.poll()
  assert.equal(view.running, false)
  assert.equal(view.streaming, '')
  assert.equal(view.messages.at(-1).content, '最终结果')
  assert.equal(view.error, '')
  assert.equal(calls, 1)
  hook.close()
})

test('后端返回同会话冲突时移除未提交的乐观消息', async () => {
  const api = client()
  api.chatStream = async () => {
    api.sessions.A.run_status = 'running'
    throw new Error('会话已有任务正在执行')
  }
  const hook = workspace(api)
  const view = await hook.flush()
  await view.send('重复请求')
  const latest = hook.render()
  assert.equal(latest.messages.length, 0)
  assert.equal(latest.draft, '重复请求')
  hook.close()
})

test('子 Agent 卡片按父会话消息排序，点击只切换右侧详情', async () => {
  const api = client()
  api.sessions.A.messages = [{ role: 'user', content: '分配任务' }, { role: 'assistant', content: '我来汇总' }]
  api.sessions.A.events = [
    { kind: 'subagent', content: '任务一', meta: { child_session_id: 'sub-worker-1', agent_id: 'worker', state: 'running', after_message_index: 0 } },
    { kind: 'subagent', content: '任务二', meta: { child_session_id: 'sub-worker-2', agent_id: 'worker', state: 'running', after_message_index: 0 } },
    { kind: 'subagent', meta: { child_session_id: 'sub-worker-1', state: 'completed' } },
    { kind: 'subagent', meta: { child_session_id: 'sub-worker-2', state: 'failed' } },
  ]
  api.sessions['sub-worker-1'] = { ...session('sub-worker-1'), messages: [
    { role: 'user', content: '任务一' }, { role: 'assistant', content: '已检查' }, { role: 'tool', content: '文件正文' },
  ] }
  api.sessions['sub-worker-2'] = session('sub-worker-2')
  api.listSessions = async () => [api.sessions.A, api.sessions.B]
  const hook = workspace(api)
  let view = await hook.flush()
  assert.deepEqual(Array.from(view.timeline, item => 'childSessionId' in item ? item.task : item.content),
    ['分配任务', '任务一', '任务二', '我来汇总'])
  assert.deepEqual(Array.from(view.cards, card => card.state), ['completed', 'failed'])
  view.selectSubAgent('sub-worker-1')
  view = await hook.flush()
  assert.equal(view.activeId, 'A')
  assert.equal(view.selectedCard.task, '任务一')
  assert.deepEqual(Array.from(view.childMessages, message => message.content), ['任务一', '已检查', '文件正文'])
  await view.loadConversation('B')
  view = hook.render()
  assert.equal(view.selectedCard, null)
  await view.loadConversation('A')
  view = hook.render()
  assert.equal(view.selectedCard.task, '任务一')
  hook.close()
})

test('子任务流式文字和消息保存实时更新详情，不重复提交任务', async () => {
  const api = client(), childStream = deferred(), parentStream = deferred()
  let childEvents, liveText, sends = 0
  api.sessions.A.messages = [{ role: 'user', content: '启动子任务' }]
  api.sessions.A.events = [{ kind: 'subagent', content: '查文件', meta: {
    child_session_id: 'sub-worker-1', agent_id: 'worker', state: 'running', after_message_index: 0,
  } }]
  api.sessions['sub-worker-1'] = { ...session('sub-worker-1'), run_status: 'running', messages: [{ role: 'user', content: '查文件' }] }
  api.listSessions = async () => [api.sessions.A, api.sessions.B]
  api.chatStream = async () => { sends++ }
  api.streamEvents = async (id, _after, onEvent, _signal, onLiveText) => {
    if (id === 'sub-worker-1') { childEvents = onEvent; liveText = onLiveText; return childStream.promise }
    return parentStream.promise
  }
  const hook = workspace(api)
  let view = await hook.flush()
  view.selectSubAgent('sub-worker-1')
  view = await hook.flush()
  liveText('正在读')
  view = hook.render()
  assert.equal(view.childStreaming, '正在读')
  assert.equal(view.activeId, 'A')
  api.sessions['sub-worker-1'] = { ...api.sessions['sub-worker-1'], messages: [
    { role: 'user', content: '查文件' }, { role: 'assistant', content: '读完了' },
  ] }
  childEvents(0, { kind: 'message_saved', title: '消息已保存' })
  view = await hook.flush()
  assert.equal(view.childMessages.at(-1).content, '读完了')
  assert.equal(sends, 0)
  childStream.resolve()
  parentStream.resolve()
  hook.close()
})

test('刷新后未完成但服务端已停止的子任务显示中断', async () => {
  const api = client()
  api.sessions.A.events = [{ kind: 'subagent', content: '检查', meta: {
    child_session_id: 'sub-worker-1', agent_id: 'worker', state: 'running', after_message_index: -1,
  } }]
  api.sessions['sub-worker-1'] = session('sub-worker-1')
  api.listSessions = async () => [api.sessions.A, api.sessions.B]
  const hook = workspace(api)
  const view = await hook.flush()
  assert.equal(view.cards[0].state, 'interrupted')
  hook.close()
})

test('主 Agent 已保存的中间回复不与后续流式文字重复', async () => {
  const api = client(), pending = deferred(), events = deferred()
  let sendDelta, onEvent
  api.chatStream = (_id, _content, onDelta, onReady) => {
    sendDelta = onDelta
    onReady()
    onDelta('先查')
    return pending.promise
  }
  api.streamEvents = (_id, _after, callback) => { onEvent = callback; return events.promise }
  const hook = workspace(api)
  let view = await hook.flush()
  const sending = view.send('任务')
  view = hook.render()
  assert.equal(view.streaming, '先查')
  api.sessions.A = { ...api.sessions.A, run_status: 'running', messages: [
    { role: 'user', content: '任务' }, { role: 'assistant', content: '先查' },
  ] }
  onEvent(0, { kind: 'message_saved', title: '消息已保存' })
  view = await hook.flush()
  assert.equal(view.streaming, '')
  assert.equal(view.messages.at(-1).content, '先查')
  sendDelta('最终')
  view = hook.render()
  assert.equal(view.streaming, '最终')
  pending.resolve()
  events.resolve()
  await sending
  hook.close()
})

test('父会话过程流断线后只重连读取，不重发聊天任务', async () => {
  const api = client(), second = deferred()
  api.sessions.A.active_subagents = true
  api.sessions.A.events = [{ kind: 'subagent', content: '查文件', meta: {
    child_session_id: 'sub-worker-1', agent_id: 'worker', state: 'running', after_message_index: -1,
  } }]
  api.sessions['sub-worker-1'] = { ...session('sub-worker-1'), run_status: 'running' }
  api.listSessions = async () => [api.sessions.A, api.sessions.B]
  let reads = 0, sends = 0
  api.streamEvents = async () => ++reads === 1 ? Promise.reject(new Error('断线')) : second.promise
  api.chatStream = async () => { sends++ }
  const hook = workspace(api)
  await hook.flush()
  assert.equal(reads, 1)
  await hook.poll()
  assert.equal(reads, 2)
  assert.equal(sends, 0)
  second.resolve()
  await hook.flush()
  hook.close()
})

test('空会话改名后列表保留自定义标题，删除当前会话切换到下一条', async () => {
  const api = client(), hook = workspace(api)
  let view = await hook.flush()
  await view.renameConversation('A', '自定义标题')
  view = hook.render()
  assert.equal(view.conversations.find(item => item.id === 'A').title, '自定义标题')
  await view.deleteConversation('A')
  view = hook.render()
  assert.equal(view.activeId, 'B')
  assert.equal(view.conversations.some(item => item.id === 'A'), false)
  assert.equal(view.session.id, 'B')
  hook.close()
})

test('编辑最后一条用户消息清除旧回复，并挡住迟到的旧会话读取', async () => {
  const api = client(), pending = deferred()
  api.sessions.A.messages = [
    { role: 'user', uuid: 'first', content: '第一轮', turn_event_index: 0 },
    { role: 'assistant', content: '第一轮回复' },
    { role: 'user', uuid: 'last', content: '旧问题', turn_event_index: 1 },
    { role: 'assistant', content: '旧回复' },
  ]
  api.sessions.A.events = [{ kind: 'status', title: '执行中', content: '第一轮' }, { kind: 'status', title: '执行中', content: '旧过程' }]
  let calls = 0, editId
  api.chatStream = (_id, content, onDelta, onReady, id) => {
    calls++
    editId = id
    onReady()
    onDelta('新片段')
    return pending.promise
  }
  const hook = workspace(api)
  let view = await hook.flush()
  const sending = view.editLatestMessage('last', '新问题')
  view = hook.render()
  assert.deepEqual(Array.from(view.messages, message => message.content), ['第一轮', '第一轮回复', '新问题'])
  assert.deepEqual(Array.from(view.session.events, event => event.content), ['第一轮'])
  assert.equal(view.streaming, '新片段')
  assert.equal(editId, 'last')
  api.sessions.A.run_status = 'running'
  view = await hook.poll()
  assert.equal(view.messages.at(-1).content, '新问题')
  assert.equal(view.session.events.length, 1)
  api.sessions.A = { ...api.sessions.A, history_version: 1, run_status: 'idle', messages: [
    ...api.sessions.A.messages.slice(0, 2), { role: 'user', uuid: 'last', content: '新问题', turn_event_index: 1 },
    { role: 'assistant', content: '新回复' },
  ], events: [{ kind: 'status', title: '执行中', content: '第一轮' }] }
  pending.resolve()
  await sending
  view = hook.render()
  assert.equal(view.messages.at(-1).content, '新回复')
  assert.equal(view.streaming, '')
  assert.equal(calls, 1)
  hook.close()
})

test('删除末轮后旧读取不能恢复被删回复，也不会重跑 Agent', async () => {
  const api = client(), pending = deferred()
  api.sessions.A.messages = [
    { role: 'user', uuid: 'first', content: '第一轮', turn_event_index: 0 },
    { role: 'assistant', content: '保留' },
    { role: 'user', uuid: 'last', content: '删除我', turn_event_index: 1 },
    { role: 'assistant', content: '旧回复' },
  ]
  const old = { ...api.sessions.A, messages: [...api.sessions.A.messages] }
  let sends = 0
  api.chatStream = async () => { sends++ }
  const hook = workspace(api)
  let view = await hook.flush()
  api.getSession = id => id === 'A' ? pending.promise : Promise.resolve(api.sessions[id])
  const lateRead = view.loadConversation('A')
  await view.deleteLatestMessage('last')
  pending.resolve(old)
  await lateRead
  view = hook.render()
  assert.deepEqual(Array.from(view.messages, message => message.content), ['第一轮', '保留'])
  assert.equal(view.session.history_version, 1)
  assert.equal(sends, 0)
  hook.close()
})

test('编辑旧会话时保留前一轮的过程事件', async () => {
  const api = client(), pending = deferred()
  api.sessions.A.messages = [
    { role: 'user', uuid: 'first', content: '第一轮' },
    { role: 'assistant', content: '完成' },
    { role: 'user', uuid: 'last', content: '第二轮' },
  ]
  api.sessions.A.events = [
    { kind: 'status', content: '第一轮过程' }, { kind: 'message_saved', title: '消息已保存' },
    { kind: 'status', content: '第二轮过程' },
  ]
  api.chatStream = () => pending.promise
  const hook = workspace(api)
  const view = await hook.flush()
  const editing = view.editLatestMessage('last', '修改后')
  assert.deepEqual(Array.from(hook.render().session.events, event => event.kind), ['status', 'message_saved'])
  pending.resolve()
  await editing
  hook.close()
})

for (const failedRead of [false, true]) {
  test(`编辑被 409 拒绝后恢复原消息，并能继续查询到任务完成（状态读取失败：${failedRead}）`, async () => {
    const api = client()
    const original = [{ role: 'user', uuid: 'last', content: '原问题', turn_event_index: 0 }, { role: 'assistant', content: '原回复' }]
    api.sessions.A = { ...api.sessions.A, messages: original, events: [{ kind: 'message_saved', title: '消息已保存' }] }
    let sends = 0
    const hook = workspace(api)
    let view = await hook.flush()
    api.chatStream = async () => {
      sends++
      api.sessions.A = { ...api.sessions.A, run_status: 'running' }
      if (failedRead) {
        let first = true
        api.getSession = async id => {
          if (first) { first = false; throw new Error('状态读取断线') }
          return api.sessions[id]
        }
      }
      throw new Error('409：会话正在执行')
    }
    await view.editLatestMessage('last', '被拒绝的修改')
    view = await hook.flush()
    assert.equal(view.session.history_version, 0)
    assert.deepEqual(Array.from(view.messages, message => message.content), ['原问题', '原回复'])
    assert.equal(view.session.events.length, 1)
    assert.equal(view.draft, '被拒绝的修改')
    api.sessions.A = { ...api.sessions.A, run_status: 'idle', messages: [...original, { role: 'assistant', content: '其他页面任务完成' }] }
    view = await hook.poll()
    assert.equal(view.running, false)
    assert.equal(view.messages.at(-1).content, '其他页面任务完成')
    assert.equal(sends, 1)
    hook.close()
  })
}

for (const operation of ['deleteConversation', 'deleteLatestMessage']) {
  test(`${operation} 等待期间阻止当前会话写入，其他会话仍能发送`, async () => {
    const api = client(), pending = deferred()
    api.sessions.A.messages = [{ role: 'user', uuid: 'last', content: '原问题', turn_event_index: 0 }]
    let deletes = 0, messageDeletes = 0, renames = 0
    const sends = []
    api.deleteSession = async id => { deletes++; await pending.promise; delete api.sessions[id] }
    api.deleteLatestUserMessage = async id => {
      messageDeletes++
      await pending.promise
      api.sessions[id] = { ...api.sessions[id], history_version: 1, messages: [], events: [] }
      return api.sessions[id]
    }
    api.renameSession = async id => { renames++; return api.sessions[id] }
    api.chatStream = async id => { sends.push(id) }
    const hook = workspace(api)
    let view = await hook.flush()
    const deleting = operation === 'deleteConversation' ? view.deleteConversation('A') : view.deleteLatestMessage('last')
    assert.equal(hook.render().mutating, true)
    await view.send('不能发送')
    await view.editLatestMessage('last', '不能编辑')
    await view.deleteConversation('A')
    await view.deleteLatestMessage('last')
    await view.renameConversation('A', '不能改名')
    assert.deepEqual(sends, [])
    assert.equal(deletes + messageDeletes, 1)
    assert.equal(renames, 0)
    await view.loadConversation('B')
    view = hook.render()
    assert.equal(view.mutating, false)
    await view.send('其他会话可以发送')
    assert.deepEqual(sends, ['B'])
    pending.resolve()
    await deleting
    assert.equal(hook.render().mutatingIds.size, 0)
    hook.close()
  })

  test(`${operation} 失败后释放操作锁，并保留消息与草稿`, async () => {
    const api = client(), pending = deferred()
    api.sessions.A.messages = [{ role: 'user', uuid: 'last', content: '原问题', turn_event_index: 0 }]
    api.deleteSession = () => pending.promise
    api.deleteLatestUserMessage = () => pending.promise
    let sends = 0
    api.chatStream = async () => { sends++ }
    const hook = workspace(api)
    let view = await hook.flush()
    view.setDraft('保留草稿')
    view = hook.render()
    const deleting = operation === 'deleteConversation' ? view.deleteConversation('A') : view.deleteLatestMessage('last')
    pending.reject(new Error('删除失败'))
    await deleting
    view = hook.render()
    assert.equal(view.mutating, false)
    assert.equal(view.messages[0].content, '原问题')
    assert.equal(view.draft, '保留草稿')
    assert.match(view.error, /删除失败/)
    await view.send('失败后可以发送')
    assert.equal(sends, 1)
    hook.close()
  })
}

test('删除响应晚到时保留后来选中的会话', async () => {
  const api = client(), pending = deferred()
  api.sessions.C = session('C')
  api.deleteSession = async id => { await pending.promise; delete api.sessions[id] }
  const hook = workspace(api)
  const view = await hook.flush()
  const deleting = view.deleteConversation('A')
  await view.loadConversation('C')
  pending.resolve()
  await deleting
  const current = hook.render()
  assert.equal(current.activeId, 'C')
  assert.equal(current.session.id, 'C')
  hook.close()
})

test('旧会话保存事件不完整时，编辑立即清理旧过程和子任务卡片', async () => {
  const api = client(), pending = deferred()
  api.sessions.A.messages = [
    { role: 'user', uuid: 'first', content: '第一轮' }, { role: 'assistant', content: '没有保存事件的旧回复' },
    { role: 'user', uuid: 'last', content: '第二轮' }, { role: 'assistant', content: '有保存事件的新回复' },
  ]
  api.sessions.A.events = [
    { kind: 'subagent', content: '第二轮子任务', meta: { child_session_id: 'sub-old', state: 'running', after_message_index: 2 } },
    { kind: 'subagent', meta: { child_session_id: 'sub-old', state: 'completed' } },
    { kind: 'message_saved', title: '消息已保存' },
  ]
  api.chatStream = () => pending.promise
  const hook = workspace(api)
  const view = await hook.flush()
  const editing = view.editLatestMessage('last', '修改后')
  const current = hook.render()
  assert.equal(current.session.events.length, 0)
  assert.equal(current.cards.length, 0)
  assert.deepEqual(Array.from(current.messages, message => message.content), ['第一轮', '没有保存事件的旧回复', '修改后'])
  api.sessions.A = { ...api.sessions.A, history_version: 1, events: [], messages: current.session.messages }
  pending.resolve()
  await editing
  hook.close()
})

test('精灵跟随当前轮的等待、思考、工具、子任务、压缩、回复和完成', async () => {
  const api = client(), task = deferred(), progress = deferred()
  let push, delta
  api.sessions.A.events = [{ kind: 'tool_status', title: '旧工具开始', meta: { state: 'started' } }]
  api.chatStream = (_id, _content, onDelta, onReady) => { delta = onDelta; onReady(); return task.promise }
  api.streamEvents = (_id, _after, onEvent) => { push = onEvent; return progress.promise }
  const hook = workspace(api)
  let view = await hook.flush()
  assert.equal(view.activity.phase, 'idle')
  const sending = view.send('检查状态')
  assert.equal(hook.render().activity.phase, 'queued', '新轮次不能沿用旧工具事件')
  push(1, { kind: 'context_usage', title: '上下文用量' })
  assert.equal(hook.render().activity.phase, 'thinking')
  push(2, { kind: 'tool_status', title: '工具开始', meta: { state: 'started', tool: 'read_file' } })
  assert.equal(hook.render().activity.phase, 'tool')
  push(3, { kind: 'tool_status', title: '工具完成', meta: { state: 'completed' } })
  assert.equal(hook.render().activity.phase, 'thinking')
  push(4, { kind: 'subagent', title: '子任务', meta: { child_session_id: 'C', state: 'running', after_message_index: 0 } })
  push(5, { kind: 'subagent', title: '子任务', meta: { child_session_id: 'D', state: 'running', after_message_index: 0 } })
  push(6, { kind: 'subagent', title: '子任务完成', meta: { child_session_id: 'D', state: 'completed' } })
  assert.equal(hook.render().activity.phase, 'subagent', '另一个子任务还在执行')
  push(7, { kind: 'subagent', title: '子任务完成', meta: { child_session_id: 'C', state: 'completed' } })
  assert.equal(hook.render().activity.phase, 'thinking')
  push(8, { kind: 'compression', title: '压缩中', meta: { state: 'started' } })
  assert.equal(hook.render().activity.phase, 'compressing')
  push(9, { kind: 'compression', title: '压缩未执行', meta: { state: 'skipped' } })
  delta('完成了')
  assert.equal(hook.render().activity.phase, 'responding')
  api.sessions.A = { ...hook.render().session, run_status: 'idle', messages: [
    ...hook.render().session.messages, { role: 'assistant', content: '完成了' },
  ] }
  task.resolve()
  progress.resolve()
  await sending
  view = await hook.flush()
  assert.equal(view.activity.phase, 'completed')
  assert.equal(view.activity.status, 'ready')
  hook.close()
})

test('精灵按会话隔离，后台运行、刷新恢复和失败均显示真实状态', async () => {
  const api = client(), progress = deferred()
  api.sessions.A = { ...session('A'), run_status: 'running', messages: [{ role: 'user', content: '执行中', turn_event_index: 0 }],
    events: [{ kind: 'tool_status', title: '工具开始', meta: { state: 'started', tool: 'read_file' } }] }
  api.streamEvents = () => progress.promise
  const hook = workspace(api)
  let view = await hook.flush()
  assert.equal(view.activity.phase, 'tool', '刷新后从保存事件恢复')
  await view.loadConversation('B')
  view = hook.render()
  assert.equal(view.activity.phase, 'background')
  assert.match(view.activity.label, /1 个后台任务/)
  assert.equal(view.status, 'ready', '其他会话运行不影响当前会话检查面板')
  api.sessions.A = { ...api.sessions.A, run_status: 'idle', run_error: '验证失败' }
  view = await hook.poll()
  assert.equal(view.activity.phase, 'idle', '后台任务结束不能让空会话显示完成')
  await view.loadConversation('A')
  view = hook.render()
  assert.equal(view.activity.phase, 'error')
  assert.equal(view.activity.status, 'error')
  progress.resolve()
  hook.close()
})

test('主会话继续运行时，已中断的旧子任务不再驱动精灵', async () => {
  const api = client(), progress = deferred()
  api.sessions.A = { ...session('A'), run_status: 'running', messages: [{ role: 'user', content: '继续任务', turn_event_index: 0 }],
    events: [{ kind: 'subagent', title: '子任务', meta: { child_session_id: 'C', state: 'running', after_message_index: 0 } }] }
  api.sessions.C = session('C')
  api.streamEvents = () => progress.promise
  const hook = workspace(api)
  const view = await hook.flush()
  assert.equal(view.cards[0].state, 'interrupted')
  assert.equal(view.activity.phase, 'thinking')
  progress.resolve()
  hook.close()
})

test('完成回复保持未读，确认阅读后恢复初始态，刷新与改名不会重新提示', async () => {
  const api = client(), preferences = new Map()
  api.sessions.A.messages = [{ role: 'user', content: '问题' }, { role: 'assistant', uuid: 'reply-1', content: '答复' }]
  let hook = workspace(api, preferences), view = await hook.flush()
  assert.equal(view.activity.phase, 'completed')
  assert.equal(view.unreadReplyId, 'reply-1')
  assert.equal(view.unreadIds.has('A'), true)
  await view.loadConversation('A')
  view = hook.render()
  assert.equal(view.activity.phase, 'completed', '选择会话不等于读过最新回复')
  view.markReplyRead('A', 'reply-1')
  view = hook.render()
  assert.equal(view.activity.phase, 'idle')
  assert.equal(view.unreadReplyId, null)
  assert.equal(view.unreadIds.has('A'), false)
  await view.renameConversation('A', '新的标题')
  assert.equal(hook.render().activity.phase, 'idle')
  hook.close()
  hook = workspace(api, preferences)
  view = await hook.flush()
  assert.equal(view.activity.phase, 'idle')
  assert.deepEqual(JSON.parse(preferences.get('qrclaw.readReplies')).A, ['reply-1'])
  hook.close()
})

test('后台完成保留未读，切换会话和迟到的阅读事件不误读其他会话或新回复', async () => {
  const api = client(), pending = deferred()
  api.chatStream = () => pending.promise
  const hook = workspace(api)
  let view = await hook.flush()
  const sending = view.send('后台任务')
  await hook.render().loadConversation('B')
  api.sessions.A = { ...api.sessions.A, messages: [{ role: 'user', content: '后台任务' }, { role: 'assistant', uuid: 'done-A', content: '完成' }] }
  pending.resolve()
  await sending
  view = await hook.flush()
  assert.equal(view.activity.phase, 'idle')
  assert.equal(view.unreadIds.has('A'), true)
  view.markReplyRead('A', 'done-A')
  assert.equal(hook.render().unreadIds.has('A'), true, '后台会话不能由迟到事件标记已读')
  await view.loadConversation('A')
  view = hook.render()
  view.markReplyRead('A', 'done-A')
  assert.equal(hook.render().activity.phase, 'idle')
  api.sessions.A = { ...api.sessions.A, history_version: 1, messages: [{ role: 'user', content: '重跑问题' }, { role: 'assistant', uuid: 'new-A', content: '新答复' }] }
  await hook.render().loadConversation('A')
  view = hook.render()
  view.markReplyRead('A', 'done-A')
  assert.equal(hook.render().unreadReplyId, 'new-A', '同样消息数量的新答复不能被旧回执清除')
  hook.close()
})

test('列表摘要能还原未打开会话的未读提示，工具与报告不算正文回复', async () => {
  const api = client(), preferences = new Map([['qrclaw.readReplies', JSON.stringify({ A: ['seen-A'] })]])
  api.listSessions = async () => [
    { ...session('A'), last_reply_id: 'seen-A' }, { ...session('B'), last_reply_id: 'unseen-B' },
    { ...session('C'), active_subagents: true, last_reply_id: 'working-C' },
  ]
  api.sessions.A.messages = [{ role: 'user', content: '执行' },
    { role: 'assistant', content: '正在调用', tool_calls: [{ id: 'call' }] },
    { role: 'tool', content: '结果' }, { role: 'assistant', kind: 'execution_report', content: '报告' }]
  const hook = workspace(api, preferences), view = await hook.flush()
  assert.equal(view.activity.phase, 'idle')
  assert.equal(view.unreadReplyId, null)
  assert.deepEqual([...view.unreadIds], ['B'])
  hook.close()
})

test('已读回复经过压缩或删除后保留状态，下一轮和失败状态不会被清除', async () => {
  const api = client(), preferences = new Map([['qrclaw.readReplies', JSON.stringify({ A: ['first', 'second'] })]])
  api.sessions.A = { ...session('A'), history_version: 2, messages: [{ role: 'user', uuid: 'u1', content: '第一轮' },
    { role: 'assistant', uuid: 'first', content: '回复' }] }
  const hook = workspace(api, preferences)
  let view = await hook.flush()
  assert.equal(view.activity.phase, 'idle')
  api.sessions.A = { ...api.sessions.A, run_status: 'running', messages: [...api.sessions.A.messages, { role: 'user', content: '下一轮' }] }
  const progress = deferred()
  api.streamEvents = () => progress.promise
  await view.loadConversation('A')
  view = await hook.flush()
  view.markReplyRead('A', 'first')
  assert.notEqual(hook.render().activity.phase, 'idle')
  api.sessions.A = { ...api.sessions.A, run_status: 'idle', run_error: '任务失败' }
  view = await hook.poll()
  assert.equal(view.activity.phase, 'error')
  assert.equal(view.unreadReplyId, null)
  progress.resolve()
  hook.close()
})

test('损坏或禁用的浏览器存储不阻断当前页面的已读确认', async () => {
  const api = client(), preferences = new Map([['qrclaw.readReplies', 'null']])
  api.sessions.A.messages = [{ role: 'user', content: '旧会话' }, { role: 'assistant', content: '没有UUID的回复' }]
  preferences.set = () => { throw new Error('浏览器禁止存储') }
  const hook = workspace(api, preferences), view = await hook.flush()
  assert.equal(view.unreadReplyId, 'legacy:0:1')
  view.markReplyRead('A', view.unreadReplyId)
  assert.equal(hook.render().activity.phase, 'idle')
  hook.close()
})

/** 沙箱里创建的数组和对象原型不同，比较前转成普通数据。 */
const plain = value => JSON.parse(JSON.stringify(value))

test('后台运行的会话轮询只查列表，任务结束后才读取一次详情', async () => {
  const api = client(), reads = []
  api.sessions.B.run_status = 'running'
  api.getSession = async id => { reads.push(id); return api.sessions[id] }
  const hook = workspace(api)
  let view = await hook.flush()
  assert.equal(view.activeId, 'A')
  assert.ok(view.runningIds.has('B'))
  reads.length = 0
  await hook.poll()
  await hook.poll()
  assert.equal(reads.length, 0, '运行中的后台会话不重复下载详情')
  api.sessions.B = { ...api.sessions.B, run_status: 'idle', messages: [{ role: 'user', content: '问' }, { role: 'assistant', content: 'B 完成' }] }
  view = await hook.poll()
  assert.equal(view.runningIds.has('B'), false)
  assert.deepEqual(reads, ['B'])
  hook.close()
})

test('过程流保存消息时带游标只读取新增部分，并按顺序拼回完整历史', async () => {
  const api = client(), pending = deferred(), process = deferred(), cursors = []
  const saved = { kind: 'message_saved', title: '消息已保存' }
  api.sessions.A = { ...api.sessions.A, messages: [{ role: 'user', content: '旧问题' }], events: [saved], event_count: 1 }
  api.getSession = async (id, cursor) => {
    cursors.push(cursor && plain(cursor))
    const full = api.sessions[id]
    if (!cursor) return full
    return { ...full, messages_offset: cursor.messages, events_offset: cursor.events, event_count: full.events.length,
      messages: full.messages.slice(cursor.messages), events: full.events.slice(cursor.events) }
  }
  let pushEvent
  api.chatStream = (_id, _content, _delta, onReady) => { onReady(); return pending.promise }
  api.streamEvents = (_id, _after, onEvent) => { pushEvent = onEvent; return process.promise }
  const hook = workspace(api)
  let view = await hook.flush()
  const sending = view.send('新问题')
  api.sessions.A = { ...api.sessions.A, run_status: 'running',
    messages: [...api.sessions.A.messages, { role: 'user', content: '新问题' }, { role: 'assistant', content: '新回复' }],
    events: [saved, saved, saved] }
  pushEvent(2, saved)
  view = await hook.flush()
  assert.deepEqual(cursors.at(-1), { historyVersion: 0, messages: 1, events: 1 })
  assert.deepEqual(plain(view.messages.map(message => message.content)), ['旧问题', '新问题', '新回复'])
  api.sessions.A = { ...api.sessions.A, run_status: 'idle' }
  pending.resolve()
  process.resolve()
  await sending
  hook.close()
})

test('已有空白会话时「新对话」直接切过去，没有空白会话才新建', async () => {
  const api = client()
  let created = 0
  api.sessions.A = { ...api.sessions.A, message_count: 1, messages: [{ role: 'user', content: '有内容' }] }
  api.createSession = async () => { created++; api.sessions.C = session('C'); return api.sessions.C }
  const hook = workspace(api)
  let view = await hook.flush()
  await view.newConversation()
  view = await hook.flush()
  assert.equal(view.activeId, 'B')
  assert.equal(created, 0)
  api.sessions.B = { ...api.sessions.B, message_count: 1, messages: [{ role: 'user', content: '也有内容' }] }
  await view.refresh()
  view = await hook.flush()
  await view.newConversation()
  view = await hook.flush()
  assert.equal(created, 1)
  assert.equal(view.activeId, 'C')
  hook.close()
})

test('删除会话同时清掉它的已读记录，列表里消失的会话也不再保留', async () => {
  const preferences = new Map([['qrclaw.readReplies', JSON.stringify({ A: ['r1'], B: ['r2'], gone: ['r3'] })]])
  const api = client()
  const hook = workspace(api, preferences)
  let view = await hook.flush()
  await view.deleteConversation('B')
  view = await hook.flush()
  assert.deepEqual(Object.keys(JSON.parse(preferences.get('qrclaw.readReplies'))), ['A'])
  hook.close()
})

test('只有正在查看的运行中会话连接过程流，切换后关闭旧流、切回来按游标续接', async () => {
  const api = client(), a = deferred(), b = deferred()
  const open = new Map(), opened = [], inFlight = new Set()
  api.chatStream = (id, _content, _delta, onReady) => {
    inFlight.add(id)
    onReady()
    return (id === 'A' ? a : b).promise.finally(() => inFlight.delete(id))
  }
  api.getSession = async id => ({ ...api.sessions[id], run_status: inFlight.has(id) ? 'running' : 'idle' })
  api.listSessions = async () => Object.values(api.sessions).map(item => ({ ...item, run_status: inFlight.has(item.id) ? 'running' : 'idle' }))
  api.streamEvents = (id, after, _onEvent, signal) => {
    opened.push([id, after])
    open.set(id, signal)
    return new Promise(resolve => signal.addEventListener('abort', () => { open.delete(id); resolve() }))
  }
  const hook = workspace(api)
  let view = await hook.flush()
  const sendingA = view.send('任务 A')
  view = await hook.flush()
  assert.deepEqual([...open.keys()], ['A'])
  await view.newConversation()
  view = await hook.flush()
  assert.equal(view.activeId, 'B')
  assert.deepEqual([...open.keys()], [], '切走后 A 的过程流关闭，聊天流继续')
  const sendingB = view.send('任务 B')
  view = await hook.flush()
  assert.deepEqual([...open.keys()], ['B'])
  view = await hook.poll()
  assert.deepEqual([...open.keys()], ['B'], '轮询不为后台会话重开过程流')
  await view.loadConversation('A')
  view = await hook.flush()
  assert.deepEqual([...open.keys()], ['A'])
  assert.equal(opened.filter(([id]) => id === 'A').length, 2)
  a.resolve()
  b.resolve()
  await Promise.all([sendingA, sendingB])
  hook.close()
})
