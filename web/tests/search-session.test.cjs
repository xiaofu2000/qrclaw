const { test } = require('node:test')
const assert = require('node:assert/strict')
const { loadModule, hookRuntime, collectNodes, textOf } = require('./helpers/load.cjs')

const plain = value => JSON.parse(JSON.stringify(value))

function fakeTimers() {
  const pending = new Map()
  let seq = 0
  return {
    pending,
    setTimeout(fn, ms) { pending.set(++seq, { fn, ms }); return seq },
    clearTimeout(id) { pending.delete(id) },
    runAll() { const items = [...pending.values()]; pending.clear(); items.forEach(item => item.fn()) },
  }
}

function mountSearchHook(api, timers) {
  const runtime = hookRuntime()
  const { useSessionSearch } = loadModule('src/features/search/useSessionSearch.ts', {
    mocks: { react: runtime.react },
    globals: { AbortController, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout },
  })
  let workspace = 'default'
  const render = () => runtime.render(() => useSessionSearch(api, workspace))
  render()
  return {
    render,
    setWorkspace(id) { workspace = id; return render() },
    async flush() {
      let view
      for (let i = 0; i < 4; i++) {
        await new Promise(resolve => setImmediate(resolve))
        view = render()
      }
      return view
    },
    close: runtime.close,
  }
}

function searchApi(handler) {
  const calls = []
  return {
    calls,
    async request(path, init) {
      calls.push({ path, signal: init?.signal })
      return handler(path)
    },
    async fetchRaw() { throw new Error('不应调用') },
  }
}

const RESULT = {
  items: [{ id: 's1', title: 'Docker 部署', updated_at: '2026-11-28 10:00', match_count: 4,
    matches: [{ message_index: 0, role: 'user', snippet: '怎么用 Docker 部署' }] }],
  total: 1,
}

test('搜索 Hook：防抖后才请求、只采用最新关键词、清空后恢复普通列表', async () => {
  const timers = fakeTimers()
  const api = searchApi(() => RESULT)
  const hook = mountSearchHook(api, timers)
  let view = hook.render()
  assert.equal(view.active, false)

  view.setQuery('dock')
  view = hook.render()
  view.setQuery('docker 部署')
  view = hook.render()
  assert.equal(view.active, true)
  assert.equal(view.loading, true, '输入后立即显示加载中')
  assert.equal(api.calls.length, 0, '防抖期间不发请求')
  assert.equal(timers.pending.size, 1, '旧关键词的定时器被取消')

  timers.runAll()
  view = await hook.flush()
  assert.equal(api.calls.length, 1)
  assert.equal(api.calls[0].path, `/v1/search/sessions?q=${encodeURIComponent('docker 部署')}&limit=20`)
  assert.equal(view.loading, false)
  assert.equal(view.items[0].id, 's1')
  assert.deepEqual(plain(view.terms), ['docker', '部署'])

  // 切换工作空间：按当前关键词重新搜索
  hook.setWorkspace('rea')
  timers.runAll()
  await hook.flush()
  assert.equal(api.calls.length, 2)

  view = hook.render()
  view.clear()
  view = hook.render()
  assert.equal(view.active, false)
  assert.equal(view.items.length, 0)
  hook.close()
})

test('搜索 Hook：旧请求被取消，出错时给出提示，没有 api 时不启用', async () => {
  const timers = fakeTimers()
  const api = searchApi(path => {
    if (path.includes('boom')) throw Object.assign(new Error('服务不可用'), { status: 500 })
    return RESULT
  })
  const hook = mountSearchHook(api, timers)
  let view = hook.render()
  view.setQuery('first')
  hook.render()
  timers.runAll()
  view = hook.render()
  view.setQuery('boom')
  hook.render()
  assert.equal(api.calls[0].signal.aborted, true, '关键词变了，旧请求被取消')
  timers.runAll()
  view = await hook.flush()
  assert.equal(view.error, '搜索失败：服务不可用')
  assert.equal(view.items.length, 0)
  hook.close()

  const empty = mountSearchHook(undefined, fakeTimers())
  view = empty.render()
  view.setQuery('docker')
  view = empty.render()
  assert.equal(view.available, false)
  assert.equal(view.active, false)
  empty.close()
})

test('关键词高亮不区分大小写，特殊字符按原文匹配', () => {
  const { splitHighlight } = loadModule('src/features/search/highlight.ts')
  assert.deepEqual(plain(splitHighlight('用 Docker 部署 docker', ['docker'])), [
    { text: '用 ', hit: false }, { text: 'Docker', hit: true }, { text: ' 部署 ', hit: false }, { text: 'docker', hit: true },
  ])
  assert.deepEqual(plain(splitHighlight('a+b=c', ['a+b'])), [{ text: 'a+b', hit: true }, { text: '=c', hit: false }])
  assert.deepEqual(plain(splitHighlight('无关键词', [])), [{ text: '无关键词', hit: false }])
})

test('搜索结果区：结果、无结果、出错、加载中各有提示，点结果打开会话', () => {
  const opened = []
  let model
  const { SessionSearch } = loadModule('src/features/search/SessionSearch.tsx', {
    mocks: name => name === './useSessionSearch' ? { useSessionSearch: () => model } : undefined,
  })
  const base = { query: 'docker', setQuery() {}, clear() {}, active: true, available: true, terms: ['docker'], resultQuery: 'docker', items: [], total: 0, loading: false, error: '' }
  const render = overrides => {
    model = { ...base, ...overrides }
    return SessionSearch({ api: {}, activeId: '', onSelect: id => opened.push(id), children: 'LIST' })
  }

  let tree = render({ items: RESULT.items, total: 1 })
  let nodes = collectNodes(tree)
  assert.ok(!textOf(tree).includes('LIST'), '有关键词时不显示普通列表')
  assert.ok(nodes.some(n => n.type === 'mark' && textOf(n) === 'Docker'), '片段里的关键词高亮')
  assert.ok(textOf(tree).includes('共 4 处'))
  nodes.find(n => n.type === 'button' && n.props.className.includes('session-search-item')).props.onClick()
  assert.deepEqual(opened, ['s1'])

  assert.ok(textOf(render({})).includes('没有找到包含「docker」的会话'))
  assert.ok(textOf(render({ error: '搜索失败：服务不可用' })).includes('搜索失败：服务不可用'))
  assert.ok(textOf(render({ loading: true })).includes('正在搜索'))
  tree = render({ query: '', active: false })
  assert.ok(textOf(tree).includes('LIST'), '没有关键词时显示普通列表')
})

test('导出：用 fetchRaw 带工作空间头下载，文件名支持中文，失败给出原因', async () => {
  const { createSearchApi, filenameFromDisposition } = loadModule('src/features/search/searchApi.ts')
  assert.equal(filenameFromDisposition(`attachment; filename="session-s1.md"; filename*=UTF-8''${encodeURIComponent('部署讨论-s1.md')}`, 'x'), '部署讨论-s1.md')
  assert.equal(filenameFromDisposition('attachment; filename="session-s1.json"', 'x'), 'session-s1.json')
  assert.equal(filenameFromDisposition(null, 'fallback.md'), 'fallback.md')

  const requested = []
  const api = {
    async request() { throw new Error('不应调用') },
    async fetchRaw(path) {
      requested.push(path)
      if (path.includes('missing')) return { ok: false, status: 404, async json() { return { detail: '会话不存在' } } }
      return {
        ok: true, status: 200,
        headers: { get: () => `attachment; filename*=UTF-8''${encodeURIComponent('部署讨论-s 1.md')}` },
        async blob() { return 'BLOB' },
      }
    },
  }
  const file = await createSearchApi(api).exportSession('s 1', 'md')
  assert.equal(requested[0], '/v1/sessions/s%201/export?format=md')
  assert.equal(file.filename, '部署讨论-s 1.md')
  assert.equal(file.blob, 'BLOB')
  await assert.rejects(createSearchApi(api).exportSession('missing', 'json'), /会话不存在/)

  // 触发浏览器下载：objectURL + 隐藏链接，用完释放
  const clicked = [], revoked = [], alerts = []
  const link = { style: {}, click() { clicked.push(this.download) }, remove() {} }
  const { exportConversation } = loadModule('src/features/search/exportSession.ts', {
    globals: {
      URL: { createObjectURL: () => 'blob:1', revokeObjectURL: url => revoked.push(url) },
      document: { createElement: () => link, body: { appendChild() {} } },
      setTimeout: fn => fn(),
      window: { alert: message => alerts.push(message) },
    },
  })
  await exportConversation(api, 's 1', 'md')
  assert.deepEqual(clicked, ['部署讨论-s 1.md'])
  assert.equal(link.href, 'blob:1')
  assert.deepEqual(revoked, ['blob:1'])
  await exportConversation(api, 'missing', 'json')
  assert.deepEqual(alerts, ['导出失败：会话不存在'])
})

test('会话列表的导出菜单：选择 Markdown / JSON 后交给 onExport，未提供时不显示', () => {
  const runtime = hookRuntime()
  const { ConversationList } = loadModule('src/features/conversations/ConversationList.tsx', { mocks: { react: runtime.react } })
  const exported = []
  const props = {
    conversations: [{ id: 's1', title: '部署讨论', updatedAt: '', messageCount: 2 }], activeId: '',
    runningIds: new Set(), unreadIds: new Set(), mutatingIds: new Set(),
    onSelect() {}, onRename() {}, onDelete() {}, onExport: (id, format) => exported.push([id, format]),
  }
  const find = (tree, label) => collectNodes(tree).find(n => n.type === 'button' && (n.props['aria-label'] === label || textOf(n) === label))
  let tree = runtime.render(() => ConversationList(props))
  find(tree, '导出会话 部署讨论').props.onClick()
  tree = runtime.render(() => ConversationList(props))
  find(tree, 'Markdown').props.onClick()
  tree = runtime.render(() => ConversationList(props))
  assert.equal(find(tree, 'Markdown'), undefined, '选完后菜单收起')
  find(tree, '导出会话 部署讨论').props.onClick()
  tree = runtime.render(() => ConversationList(props))
  find(tree, 'JSON').props.onClick()
  assert.deepEqual(plain(exported), [['s1', 'md'], ['s1', 'json']])

  tree = runtime.render(() => ConversationList({ ...props, onExport: undefined }))
  assert.equal(find(tree, '导出会话 部署讨论'), undefined)
  runtime.close()
})
