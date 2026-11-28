const { test } = require('node:test')
const assert = require('node:assert/strict')
const { loadModule, hookRuntime, collectNodes, textOf } = require('./helpers/load.cjs')

/** 模块在独立上下文里运行，数组要转成本上下文的普通值再比较。 */
const plain = value => JSON.parse(JSON.stringify(value))
/** 展开元素树里的无状态子组件，便于检查它们输出的内容。 */
function expand(node) {
  if (Array.isArray(node)) return node.map(expand)
  if (!node || typeof node !== 'object' || !node.props) return node
  if (typeof node.type === 'function') return expand(node.type(node.props))
  return { ...node, props: { ...node.props, children: expand(node.props.children) } }
}

const sys = { role: 'system', content: '你是助手' }
const user = { role: 'user', content: '你好' }
const reply = { role: 'assistant', content: '', tool_calls: [{ id: 'c1', function: { name: 'read_file', arguments: '{}' } }] }
const tool = { role: 'tool', tool_call_id: 'c1', content: '文件内容' }
const summary = (index, code = 'react', turn = 'u1') => ({ index, code, label: `${code} ${index}`, turn_id: turn, model: 'm', created_at: '2026-01-01T10:00:00',
  duration_ms: 10, prompt_tokens: 8, completion_tokens: 2, total_tokens: 10, message_count: 2, tool_calls: [], error: null })

/** 假接口：按会话返回列表与详情，记录每次请求。 */
function client(lists, details) {
  const calls = []
  return { calls,
    async listTraces(sessionId) {
      calls.push(['list', sessionId])
      if (!lists[sessionId]) throw Object.assign(new Error('会话不存在'), { status: 404 })
      return { items: lists[sessionId], total: lists[sessionId].length }
    },
    async getTrace(sessionId, index) { calls.push(['get', sessionId, index]); return details[`${sessionId}:${index}`] },
  }
}

function harness(api, initial) {
  const runtime = hookRuntime(), timers = new Map()
  let timerId = 0, props = { ...initial }
  const { useTraces } = loadModule('src/features/trace/useTraces.ts', { mocks: { react: runtime.react }, globals: {
    AbortController, setTimeout: (fn, delay) => { timers.set(++timerId, { fn, delay }); return timerId }, clearTimeout: id => timers.delete(id),
  } })
  const render = () => runtime.render(() => useTraces(api, props.sessionId, props.refreshKey, props.running))
  render()
  return { timers, render,
    set(change) { props = { ...props, ...change }; return render() },
    async flush() { let view; for (let i = 0; i < 5; i++) { await new Promise(resolve => setImmediate(resolve)); view = render() } return view },
    async tick() { const pending = [...timers.values()]; timers.clear(); pending.forEach(({ fn }) => fn()); return this.flush() },
    close: runtime.close,
  }
}

test('读取列表并按轮次分组；会话不存在时显示为空而不是报错', async () => {
  const api = client({ chat: [summary(0, 'router'), summary(1), summary(2, 'react', 'u2')] }, {})
  const hook = harness(api, { sessionId: 'chat', refreshKey: 0, running: false })
  let view = await hook.flush()
  assert.equal(view.loading, false)
  assert.deepEqual(plain(view.turns.map(turn => turn.items.length)), [2, 1])
  assert.equal(view.totals.total, 30)
  assert.equal(hook.timers.size, 0, '空闲时不轮询')
  view = hook.set({ sessionId: 'missing' })
  assert.deepEqual(plain(view.items), [], '切换会话时立即清空旧列表')
  view = await hook.flush()
  assert.deepEqual(plain([view.items, view.error, view.loading]), [[], '', false])
  hook.close()
})

test('任务运行中定时刷新，refreshKey 变化时重新读取，结束后停止轮询', async () => {
  const lists = { chat: [summary(0)] }
  const api = client(lists, {})
  const hook = harness(api, { sessionId: 'chat', refreshKey: 1, running: true })
  let view = await hook.flush()
  assert.equal(view.items.length, 1)
  assert.equal([...hook.timers.values()][0].delay, 3000)
  lists.chat = [summary(0), summary(1)]
  view = await hook.tick()
  assert.equal(view.items.length, 2)
  lists.chat = [summary(0), summary(1), summary(2)]
  hook.set({ refreshKey: 2, running: false })
  view = await hook.flush()
  assert.equal(view.items.length, 3)
  assert.equal(hook.timers.size, 0)
  hook.close()
})

test('打开一条时同时读取上一次同类调用，算出新增消息；前后切换复用缓存', async () => {
  const api = client({ chat: [summary(0), summary(1, 'compress'), summary(2)] }, {
    'chat:0': { ...summary(0), messages: [sys, user], tools: [], response: null },
    'chat:1': { ...summary(1, 'compress'), messages: [user], tools: [], response: null },
    'chat:2': { ...summary(2), messages: [sys, user, reply, tool], tools: [], response: null },
  })
  const hook = harness(api, { sessionId: 'chat', refreshKey: 0, running: false })
  let view = await hook.flush()
  view.select(2)
  view = await hook.flush()
  assert.equal(view.previous.index, 0, '跳过中间的压缩调用，和上一次 ReAct 对比')
  assert.deepEqual(plain(view.diff.changes), ['same', 'same', 'new', 'new'])
  assert.deepEqual(api.calls.filter(call => call[0] === 'get').map(call => call[2]).sort(), [0, 2])
  assert.equal(view.hasNext, false)
  view.showPrevious(); view = await hook.flush()
  assert.equal(view.selected.index, 1)
  assert.equal(view.previous, null)
  assert.deepEqual(plain(view.diff.changes), ['new'])
  view.showPrevious(); view = await hook.flush()
  assert.equal(view.selected.index, 0)
  assert.deepEqual(api.calls.filter(call => call[0] === 'get').map(call => call[2]).sort(), [0, 1, 2], '读过的不再重复请求')
  view.close(); view = hook.render()
  assert.equal(view.selected, null)
  hook.close()
})

test('查看层标出新增消息，Esc 关闭', async () => {
  const api = client({ chat: [summary(0), summary(1)] }, {
    'chat:0': { ...summary(0), messages: [sys, user], tools: [], response: null },
    'chat:1': { ...summary(1), messages: [sys, user, reply, tool], tools: [{ type: 'function', function: { name: 'read_file', description: '读文件' } }],
      response: { content: '答案', reasoning_content: null, tool_calls: [], finish_reason: 'stop' } },
  })
  const hook = harness(api, { sessionId: 'chat', refreshKey: 0, running: false })
  let view = await hook.flush()
  view.select(1)
  view = await hook.flush()

  const runtime = hookRuntime(), listeners = new Map()
  const document = { addEventListener: (type, fn) => listeners.set(type, fn), removeEventListener: type => listeners.delete(type) }
  const icon = () => null
  const { TraceDialog } = loadModule('src/features/trace/TraceViewer.tsx', { globals: { document }, mocks: {
    react: runtime.react, 'lucide-react': new Proxy({}, { get: () => icon }), './useTraces': {}, './traceApi': {},
  } })
  let closed = 0
  const model = { ...view, close: () => { closed++ } }
  const nodes = collectNodes(expand(runtime.render(() => TraceDialog({ model }))))
  const badges = nodes.filter(node => node.props.className?.startsWith('trace-badge'))
  assert.deepEqual(badges.map(textOf), ['新增', '新增'])
  const page = textOf(nodes[0])
  assert.match(page, /新增 2 条/)
  assert.match(page, /工具定义（1 个）/)
  assert.match(page, /答案/)
  listeners.get('keydown')({ key: 'Escape' })
  assert.equal(closed, 1)
  runtime.close()
  hook.close()
})
