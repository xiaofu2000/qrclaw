const { test } = require('node:test')
const assert = require('node:assert/strict')
const { loadModule, collectNodes, textOf } = require('./helpers/load.cjs')

const Markdown = ({ children }) => children
const check = { added: ['新页'], removed: ['旧页'], changed: ['偏好'], merged: { 笔记B: '笔记A' }, problems: [{ level: 'warning', page: '偏好', detail: '没有摘要' }], page_count: 3, base_page_count: 3 }
const detail = (extra = {}) => ({
  id: 'drm_1', status: 'running', stage: 'analyze', instructions: '', created_at: '2026-11-28T10:00:00', ended_at: null, applied_at: null, archived_at: null,
  usage: { input_tokens: 0, output_tokens: 0 }, error: null, check: null,
  sessions: [
    { id: 's1', title: '注释语言', status: 'done', steps: 4, summary: '改了偏好页', error: null, changes: 1, agent: 'analyzer-01' },
    { id: 's2', title: '部署方式', status: 'running', steps: 2, summary: '', error: null },
    { id: 's3', title: '空会话', status: 'skipped', steps: 0, summary: '没有可读的正文', error: null },
  ],
  organizer: { status: 'pending', steps: 0, summary: '', error: null }, ...extra,
})

/** 用替身 ViewModel 渲染真实面板；交互只记录调用。 */
function panel(overrides = {}) {
  const calls = [], slots = []
  let cursor = 0
  const record = name => (...args) => { calls.push([name, ...args]) }
  const model = { open: true, mode: 'detail', active: null, candidates: null, picked: [], instructions: '', conflictId: '', history: null, showArchived: false,
    dreamId: 'drm_1', detail: detail(), agent: '', steps: null, stepsState: 'idle', pageName: '', page: null, preview: null, error: '', notice: '', mutating: false,
    ...Object.fromEntries(['openPanel', 'closePanel', 'showNew', 'showHistory', 'viewDream', 'togglePick', 'pickAll', 'setInstructions', 'start', 'setShowArchived',
      'openAgent', 'closeAgent', 'openPage', 'closePage', 'prepareApply', 'cancelApply', 'confirmApply', 'archive', 'cancel'].map(name => [name, record(name)])),
    ...overrides }
  const react = { useState(initial) { const i = cursor++; slots[i] ??= { value: initial }; return [slots[i].value, value => { slots[i].value = value }] } }
  const { DreamPanel } = loadModule('src/features/memory/dream/DreamPanel.tsx', { mocks: { react, 'react-markdown': { default: Markdown }, 'remark-gfm': { default: {} } } })
  let nodes = []
  const view = { model, calls,
    render() { cursor = 0; nodes = collectNodes(DreamPanel({ dream: model })); return view },
    text() { return textOf(nodes[0]) },
    all(match) { return nodes.filter(match) },
    find(match) { const node = nodes.find(match); assert.ok(node, '应找到指定元素'); return node },
    button(text) { return view.find(node => node.type === 'button' && textOf(node).includes(text)) },
  }
  return view.render()
}
const hasClass = name => node => typeof node.props?.className === 'string' && node.props.className.split(' ').includes(name)

test('步骤条标明哪几步是固定代码、哪几步是 Agent，并显示当前阶段', () => {
  const view = panel()
  const stages = view.all(hasClass('dream-stage'))
  assert.equal(stages.length, 5)
  assert.deepEqual(stages.map(node => node.props.className.split(' ')[1]), ['code', 'agent', 'agent', 'code', 'human'])
  assert.deepEqual(stages.map(node => node.props.className.split(' ')[2]), ['done', 'current', 'waiting', 'waiting', 'waiting'])
  assert.equal(stages[1].props['aria-current'], 'step')
  assert.match(textOf(stages[0]), /固定代码/); assert.match(textOf(stages[1]), /Agent · 多个分析员/)
  const failed = panel({ detail: detail({ status: 'failed', stage: 'organize', error: '整理员运行失败' }) })
  assert.deepEqual(failed.all(hasClass('dream-stage')).map(node => node.props.className.split(' ')[2]), ['done', 'done', 'failed', 'waiting', 'waiting'])
  assert.match(failed.text(), /失败原因：整理员运行失败/)
})

test('分析员旁注明各自独立；运行中的分析员按序号推出名字，点开回看过程', () => {
  const view = panel()
  assert.match(view.text(), /每个会话一个/)
  assert.match(view.text(), /互相看不到对方的上下文/)
  assert.match(view.text(), /完成 2 \/ 3 · 1 个正在运行/)
  view.button('部署方式').props.onClick()
  assert.deepEqual(view.calls.at(-1), ['openAgent', 'analyzer-02'])
  view.button('统一整理整个副本').props.onClick()
  assert.deepEqual(view.calls.at(-1), ['openAgent', 'organizer'])
  view.button('取消整理').props.onClick()
  assert.deepEqual(view.calls.at(-1), ['cancel'])
})

test('Agent 还没开始（404）显示「还没开始」，跳过的会话说明原因', () => {
  let view = panel({ agent: 'analyzer-02', stepsState: 'missing' })
  assert.match(textOf(view.find(hasClass('dream-steps'))), /还没开始/)
  view = panel({ agent: 'analyzer-03', stepsState: 'missing' })
  assert.match(textOf(view.find(hasClass('dream-steps'))), /没有可读的正文/)
})

test('过程回看：系统提示词默认折叠，按步骤展示模型说的话、工具参数、工具返回和每步用量', () => {
  const steps = { role: 'dream_analyzer', task: '整理会话 s1', status: 'done', summary: '改了偏好页', system_prompt: '你是分析员。',
    available_tools: ['memory_read', 'transcript_read'], max_steps: 40, usage: { input_tokens: 300, output_tokens: 20 }, changes: [{ action: 'update', page: '偏好' }],
    steps: [
      { index: 1, content: '先读会话', reasoning: '要先看原文', tools: [{ name: 'transcript_read', arguments: { offset: 0 }, result: '[用户] 以后注释用中文' }], usage: { input_tokens: 120, output_tokens: 8 } },
      { index: 2, content: '改了偏好页', tools: [], usage: { input_tokens: 180, output_tokens: 12 } },
    ] }
  const view = panel({ agent: 'analyzer-01', stepsState: 'ready', steps })
  const box = view.find(hasClass('dream-steps')), text = textOf(box)
  const prompt = view.find(node => node.type === 'details' && textOf(node).includes('系统提示词'))
  assert.equal(prompt.props.open, undefined, '系统提示词默认折叠')
  assert.match(textOf(prompt), /你是分析员。/)
  assert.match(text, /第 1 步/); assert.match(text, /输入 120 · 输出 8 token/)
  assert.match(text, /transcript_read/); assert.match(text, /读分配给自己的会话记录/)
  assert.match(text, /"offset": 0|\{"offset":0\}|offset/)
  assert.match(text, /以后注释用中文/)
  assert.match(text, /模型的思考过程/)
  assert.match(text, /没有调用工具 → 循环结束/)
  assert.match(text, /最多 40 步/)
  assert.match(text, /修改正文 · 偏好/)
})

test('旧的过程记录没有系统提示词和每步用量时也能正常显示', () => {
  const steps = { role: 'dream_organizer', task: '整理', status: 'done', summary: '完成', usage: { input_tokens: 10, output_tokens: 5 },
    steps: [{ index: 1, content: '', tools: [{ name: 'memory_list', arguments: '{}', result: '' }] }] }
  const view = panel({ agent: 'organizer', stepsState: 'ready', steps })
  const text = textOf(view.find(hasClass('dream-steps')))
  assert.match(text, /没有保存系统提示词/)
  assert.match(text, /没有文字，直接调用工具/)
  assert.match(text, /输入 10 · 输出 5 token/)
  assert.doesNotMatch(text, /undefined|NaN/)
})

test('结果列出新增、修改、删除、合并和检查问题，点开一页看逐行对比', () => {
  const page = { name: '偏好', new: { content: '回答用中文\n注释用中文', description: '用户偏好', tags: ['偏好'], related: [] },
    before: { content: '回答用中文', description: '偏好', tags: ['偏好'], related: [] }, current: { content: '回答用中文', description: '偏好', tags: ['偏好'], related: [] } }
  const view = panel({ detail: detail({ status: 'completed', stage: 'done', check }), pageName: '偏好', page })
  const text = view.text()
  for (const label of ['新增 1', '修改 1', '删除 1', '合并 1', '笔记B → 笔记A', '检查发现的问题 1', '没有摘要']) assert.ok(text.includes(label), `应显示 ${label}`)
  view.button('新页').props.onClick()
  assert.deepEqual(view.calls.at(-1), ['openPage', '新页'])
  const diff = view.find(hasClass('dream-diff'))
  assert.ok(view.all(hasClass('add')).some(node => textOf(node) === '+ 注释用中文'))
  assert.match(textOf(diff), /回答用中文/)
  assert.match(textOf(view.find(hasClass('dream-meta-diff'))), /摘要偏好用户偏好/)
})

test('切换确认框列出整理期间原库的改动，并说明聊天删改不会自动撤销', () => {
  const preview = { changed_since_start: ['整理期间新页'], deleted_since_start: [], check }
  let view = panel({ detail: detail({ status: 'completed', stage: 'done', check }) })
  view.button('切换到新库').props.onClick()
  assert.deepEqual(view.calls.at(-1), ['prepareApply'])
  view.button('放弃这次整理').props.onClick()
  view.render()
  assert.deepEqual(view.calls.filter(([name]) => name === 'archive'), [], '放弃先确认')
  view.button('确认放弃').props.onClick()
  assert.deepEqual(view.calls.at(-1), ['archive'])

  view = panel({ detail: detail({ status: 'completed', stage: 'done', check }), preview })
  const dialog = view.find(node => node.props?.role === 'alertdialog')
  const text = textOf(dialog)
  assert.match(text, /整理期间新页/); assert.match(text, /一并带上/)
  assert.match(text, /不会自动撤销/); assert.match(text, /版本与恢复/)
  view.button('确认切换').props.onClick()
  assert.deepEqual(view.calls.at(-1), ['confirmApply'])
})

test('发起页默认勾选、409 提示带查看入口；历史显示触发方式标签', () => {
  const candidates = [{ id: 's1', title: '注释语言', updated_at: '2026-11-27T10:00:00', message_count: 4, selected: true }]
  let view = panel({ mode: 'new', candidates, picked: ['s1'], error: '已经有一次记忆整理正在进行', conflictId: 'drm_9' })
  assert.equal(view.find(node => node.type === 'input' && node.props.type === 'checkbox').props.checked, true)
  assert.match(textOf(view.button('开始整理')), /1 个会话/)
  view.button('查看正在进行的整理').props.onClick()
  assert.deepEqual(view.calls.at(-1), ['viewDream', 'drm_9'])
  view = panel({ mode: 'new', candidates, picked: [] })
  assert.equal(view.button('开始整理').props.disabled, true, '没勾选会话不能开始')

  const item = (id, trigger) => ({ ...detail({ id, status: 'completed', stage: 'done' }), session_count: 1, trigger })
  view = panel({ mode: 'history', history: [item('drm_a', 'schedule'), item('drm_b', 'chat'), item('drm_c')] })
  const tags = view.all(hasClass('dream-tag')).map(textOf)
  assert.deepEqual(tags, ['定时', '对话触发', '手动'])
  view.find(hasClass('dream-history-item')).props.onClick()
  assert.deepEqual(view.calls.at(-1), ['viewDream', 'drm_a'])
})

test('逐行差异：只标出改动，大段未改动的内容折叠', () => {
  const { lineDiff, foldDiff } = loadModule('src/features/memory/dream/lineDiff.ts')
  const before = Array.from({ length: 20 }, (_, i) => `第${i}行`).join('\n')
  const after = before.replace('第10行', '第十行') + '\n新增一行'
  const lines = lineDiff(before, after)
  assert.deepEqual(Array.from(lines.filter(line => line.kind !== 'same'), line => `${line.kind}:${line.text}`), ['del:第10行', 'add:第十行', 'add:新增一行'])
  const chunks = foldDiff(lines)
  assert.equal(chunks[0].kind, 'skip'); assert.equal(chunks[0].count, 7)
  assert.ok(chunks.some(chunk => chunk.kind === 'skip' && chunk.count === 3), '两处改动之间省略 3 行')
  assert.deepEqual(Array.from(lineDiff('一样', '一样'), line => line.kind), ['same'])
  assert.deepEqual(Array.from(lineDiff('', 'a').filter(line => line.kind !== 'same'), line => line.kind), ['del', 'add'])
})

test('分析员名字和后端规则一致：跑完用记录里的名字，运行中按序号推出', () => {
  const { analyzerName, stageStates } = loadModule('src/features/memory/dream/dreamText.ts')
  assert.equal(analyzerName({ agent: 'analyzer-07' }, 0), 'analyzer-07')
  assert.equal(analyzerName({}, 0), 'analyzer-01')
  assert.equal(analyzerName({}, 11), 'analyzer-12')
  assert.deepEqual(Array.from(stageStates({ status: 'completed', stage: 'done', applied_at: null, archived_at: null })), ['done', 'done', 'done', 'done', 'current'])
  assert.deepEqual(Array.from(stageStates({ status: 'completed', stage: 'done', applied_at: 'x', archived_at: null })), ['done', 'done', 'done', 'done', 'done'])
  assert.deepEqual(Array.from(stageStates({ status: 'canceled', stage: 'analyze' })), ['done', 'failed', 'waiting', 'waiting', 'waiting'])
})
