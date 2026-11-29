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
    dreamId: 'drm_1', detail: detail(), agent: '', preflight: null, preflightLoading: false, steps: null, stepsState: 'idle', pageName: '', page: null, preview: null, error: '', notice: '', mutating: false,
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

const candidates = [{ id: 's1', title: '注释语言', updated_at: '2026-11-27T10:00:00', message_count: 4, selected: true }]
const preflight = (extra = {}) => ({ level: 'ok', messages: [], store: { pages: 21, bytes: 108883, tokens: 38000 },
  limits: { warn_pages: 60, warn_bytes: 307200, max_tokens: 194000, context_tokens: 485000 }, sessions: { count: 6, tokens: 52000 }, estimate: { input_tokens: 930000 }, ...extra })
const startPanel = extra => panel({ mode: 'new', candidates, picked: ['s1'], ...extra })
const checkBox = view => textOf(view.find(node => node.props?.['aria-label'] === '发起前检查'))

test('发起前检查：在整理方向之后、开始按钮之前，显示记忆库大小、上限和粗略的预估用量', () => {
  const view = startPanel({ preflight: preflight() })
  const order = view.all(node => node.props?.['aria-label'] === '整理方向' || node.props?.['aria-label'] === '发起前检查' || hasClass('dream-start-actions')(node))
  assert.deepEqual(order.map(node => node.props['aria-label'] || 'start'), ['整理方向', '发起前检查', 'start'])
  const text = checkBox(view)
  assert.match(text, /21 页 · 106 KB · 约 3\.8 万 token/)
  assert.match(text, /上限约 19\.4 万 token，已用 20%/)
  assert.match(text, /约 93 万 输入 token/)
  assert.match(text, /勾选的 6 个会话约 5\.2 万 token/)
  assert.match(text, /粗略估计，实际可能相差数倍/)
  assert.match(text, /超过 60 页或 300 KB 会提醒/)
  assert.match(text, /约 48\.5 万 token/)
  assert.doesNotMatch(text, /undefined|NaN/)
  assert.equal(view.all(hasClass('dream-warning')).length, 0, 'ok 时不显示提醒')
  assert.equal(view.button('开始整理').props.disabled, false)
})

test('发起前检查：warn 显示提醒仍可发起；blocked 禁用开始按钮并说明原因', () => {
  let view = startPanel({ preflight: preflight({ level: 'warn', messages: ['记忆库已有 72 页，超过提醒线 60 页，整理会比较慢。'] }) })
  const warning = view.find(hasClass('dream-warning'))
  assert.equal(warning.props.role, 'status'); assert.ok(!warning.props.className.includes('blocked'))
  assert.match(textOf(warning), /超过提醒线 60 页/)
  assert.equal(view.button('开始整理').props.disabled, false, 'warn 仍可发起')
  view.button('开始整理').props.onClick()
  assert.deepEqual(view.calls.at(-1), ['start'])

  view = startPanel({ preflight: preflight({ level: 'blocked', messages: ['记忆库约 25 万 token，超过上限约 19.4 万，不能发起整理。'] }) })
  const blocked = view.find(hasClass('dream-warning'))
  assert.equal(blocked.props.role, 'alert'); assert.ok(blocked.props.className.split(' ').includes('blocked'))
  assert.match(textOf(blocked), /超过上限约 19\.4 万，不能发起整理/)
  assert.equal(view.button('开始整理').props.disabled, true, 'blocked 时不能发起')
  assert.match(textOf(view.find(hasClass('dream-start-actions'))), /记忆库太大，现在不能发起/)
  assert.ok(view.find(hasClass('dream-preflight')).props.className.split(' ').includes('blocked'))
  view = startPanel({ preflight: preflight({ level: 'blocked', messages: [] }) })
  assert.match(textOf(view.find(hasClass('dream-warning'))), /超过了一次能整理的上限/, '后端没给原因时也说明')
})

test('发起前检查：还没回来显示正在检查，重新检查时保留旧结果，读不到时说明仍可发起', () => {
  let view = startPanel({ preflightLoading: true })
  assert.match(checkBox(view), /正在检查/)
  assert.equal(view.button('开始整理').props.disabled, false)
  view = startPanel({ preflight: preflight(), preflightLoading: true })
  assert.match(checkBox(view), /正在重新检查/); assert.match(checkBox(view), /约 93 万 输入 token/)
  view = startPanel()
  assert.match(checkBox(view), /暂时无法预估.*仍然可以发起/)
  assert.equal(view.button('开始整理').props.disabled, false, '预检失败不挡发起')
  view = startPanel({ error: '记忆库太大（约 25 万 token），请先清理一些页面' })
  assert.match(textOf(view.find(node => node.props?.role === 'alert')), /记忆库太大（约 25 万 token）/, '发起被拒绝时显示后端给的原因')
})

test('部分完成：状态写「部分完成，等你确认」，结果上方说明原因，仍然可以切换或放弃', () => {
  const organizer = { status: 'incomplete', steps: 40, summary: '', error: null, changes: 6 }
  const view = panel({ detail: detail({ status: 'completed', stage: 'done', check, partial_reason: '整理员达到 40 步上限，没有整理完', organizer }) })
  const status = view.find(node => hasClass('dream-status')(node) && textOf(node).includes('部分完成'))
  assert.equal(textOf(status), '部分完成，等你确认'); assert.ok(status.props.className.split(' ').includes('partial'))
  const result = view.find(node => node.props?.['aria-label'] === '整理结果')
  const notice = view.find(hasClass('dream-partial'))
  assert.ok(collectNodes(result).includes(notice), '说明放在结果里、列表上方')
  assert.match(textOf(notice), /这次整理只完成了一部分：整理员达到 40 步上限，没有整理完/)
  assert.match(textOf(notice), /分析员的结果和整理员已完成的部分仍然可以检查和切换；没整理完的地方（比如重复的页面）可能还在/)
  const card = view.find(node => hasClass('dream-agent')(node) && textOf(node).includes('统一整理整个副本'))
  assert.ok(card.props.className.split(' ').includes('incomplete'))
  assert.match(textOf(card), /没整理完/); assert.match(textOf(card), /步数用完了，没有整理完/)
  assert.ok(view.button('切换到新库')); assert.ok(view.button('放弃这次整理'))

  const failed = panel({ detail: detail({ status: 'completed', stage: 'done', check, partial_reason: '整理员运行失败：模型超时', organizer: { status: 'failed', steps: 3, summary: '', error: '模型超时' } }) })
  assert.match(textOf(failed.find(node => hasClass('dream-agent')(node) && textOf(node).includes('统一整理整个副本'))), /中途出错，没有整理完/)
  assert.ok(failed.button('切换到新库'))
  const whole = panel({ detail: detail({ status: 'completed', stage: 'done', check, organizer: { status: 'done', steps: 9, summary: '整理好了', error: null } }) })
  assert.equal(whole.all(hasClass('dream-partial')).length, 0); assert.equal(whole.all(hasClass('dream-agent-note')).length, 0)
  assert.match(whole.text(), /已完成，等你确认/)
})

test('历史列表显示部分完成的原因；旧记录没有 partial_reason 时照旧显示', () => {
  const item = (id, extra) => ({ ...detail({ id, status: 'completed', stage: 'done', ...extra }), session_count: 1 })
  const old = item('drm_old'); delete old.partial_reason
  const view = panel({ mode: 'history', history: [item('drm_a', { partial_reason: '整理员达到 40 步上限，没有整理完' }), old] })
  const rows = view.all(hasClass('dream-history-item')).map(textOf)
  assert.match(rows[0], /部分完成，等你确认/); assert.match(rows[0], /只完成了一部分：整理员达到 40 步上限，没有整理完/)
  assert.match(rows[1], /已完成，等你确认/); assert.doesNotMatch(rows[1], /部分完成|undefined/)
})

test('文字：粗略数字、大小、状态和整理员「没整理完」的标签', () => {
  const { roughText, bytesText, shareText, dreamStatusText, agentStatusLabels } = loadModule('src/features/memory/dream/dreamText.ts')
  assert.deepEqual([99_994_999, 99_999_999, 100_000_000].map(roughText), ['9999 万', '1 亿', '1 亿'], '接近 1 亿时不会写成 10000 万')
  assert.deepEqual([930000, 194000, 38000, 52000, 485000, 1234567, 250000000, 8460, 640, 0, undefined].map(roughText),
    ['93 万', '19.4 万', '3.8 万', '5.2 万', '48.5 万', '123 万', '2.5 亿', '8,500', '640', '0', '0'])
  assert.deepEqual([108883, 307200, 5300, 900, 3 * 1024 * 1024 + 300000, 0].map(bytesText), ['106 KB', '300 KB', '5.2 KB', '900 字节', '3.3 MB', '0 字节'])
  assert.equal(shareText(38000, 194000), '20%'); assert.equal(shareText(1, 0), null)
  const base = { status: 'completed', applied_at: null, archived_at: null }
  assert.equal(dreamStatusText({ ...base, partial_reason: '整理员没跑完' }), '部分完成，等你确认')
  assert.equal(dreamStatusText({ ...base, partial_reason: null }), '已完成，等你确认')
  assert.equal(dreamStatusText(base), '已完成，等你确认', '旧记录没有这个字段')
  assert.equal(dreamStatusText({ ...base, partial_reason: '整理员没跑完', applied_at: 'x' }), '已切换到新库')
  assert.equal(dreamStatusText({ ...base, partial_reason: '整理员没跑完', archived_at: 'x' }), '已放弃')
  assert.equal(agentStatusLabels.incomplete, '没整理完')
})
