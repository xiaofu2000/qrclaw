const { test } = require('node:test')
const assert = require('node:assert/strict')
const { loadModule } = require('./helpers/load.cjs')

const model = loadModule('src/features/trace/traceModel.ts')
/** 模块在独立上下文里运行，数组要转成本上下文的普通值再比较。 */
const plain = value => JSON.parse(JSON.stringify(value))
const sys = { role: 'system', content: '你是助手' }
const user = { role: 'user', content: '读一下 a.txt' }
const call = { role: 'assistant', content: '', tool_calls: [{ id: 'c1', function: { name: 'read_file', arguments: '{"path":"a.txt"}' } }] }
const result = { role: 'tool', tool_call_id: 'c1', content: 'hi' }
const item = (index, code, turn, tokens = 10) => ({ index, code, label: code, turn_id: turn, total_tokens: tokens, prompt_tokens: tokens - 2,
  completion_tokens: 2, duration_ms: 100, message_count: 0, tool_calls: [], model: 'm', created_at: '2026-01-01T10:00:00', error: null })

test('ReAct 下一步只把助手回复和工具结果标为新增', () => {
  const diff = model.diffMessages([sys, user], [sys, user, call, result])
  assert.deepEqual(plain(diff.changes), ['same', 'same', 'new', 'new'])
  assert.deepEqual([diff.kept, diff.added, diff.changed, diff.removed], [2, 2, 0, 0])
  const lines = model.describeDiff(diff, item(0, 'react', 't'), 'ReAct 第 2 步')
  assert.match(lines[0], /沿用 2 条，新增 2 条/)
  assert.match(lines[1], /追加到末尾/)
})

test('压缩后旧消息被摘要替换：同角色记为改动，多出的旧消息记为去掉', () => {
  const before = [sys, { role: 'user', content: '旧问题 1' }, { role: 'assistant', content: '旧回答 1' }, { role: 'user', content: '旧问题 2' }, user]
  const after = [sys, { role: 'user', content: '[摘要] 之前聊了两个问题' }, user]
  const diff = model.diffMessages(before, after)
  assert.deepEqual(plain(diff.changes), ['same', 'changed', 'same'])
  assert.deepEqual([diff.kept, diff.added, diff.changed, diff.removed], [2, 0, 1, 2])
  assert.match(model.describeDiff(diff, item(0, 'react', 't'), 'x').join(''), /上下文压缩/)
})

test('没有可对比的上一次调用时全部算新增', () => {
  const diff = model.diffMessages(null, [sys, user])
  assert.deepEqual(plain(diff.changes), ['new', 'new'])
  assert.match(model.describeDiff(diff, null, '路由判断')[0], /第一次「路由判断」/)
})

test('只和同类调用对比，按轮次分组并合计用量', () => {
  const items = [item(0, 'router', 'a'), item(1, 'react', 'a', 30), item(2, 'compress', 'b'), item(3, 'react', 'b', 50)]
  assert.equal(model.previousComparable(items, 3).index, 1)
  assert.equal(model.previousComparable(items, 2), null)
  assert.equal(model.previousComparable(items, 99), null)
  const turns = model.groupByTurn(items)
  assert.deepEqual(plain(turns.map(turn => [turn.number, turn.turnId, turn.items.length, turn.totals.total])), [[1, 'a', 2, 40], [2, 'b', 2, 60]])
  assert.equal(model.sumTraces(items).total, 100)
})

test('多段内容展开成文字，图片只显示占位，工具参数格式化', () => {
  const text = model.messageText([{ type: 'text', text: '看图' }, { type: 'image_url', image_url: { url: '[图片 image/png，已省略]' } }])
  assert.equal(text, '看图\n[图片 image/png，已省略]')
  assert.equal(model.roleLabel(call), '助手（要调用工具）')
  assert.equal(model.roleLabel(sys), '系统提示词')
  assert.equal(model.prettyArguments('{"a":1}'), '{\n  "a": 1\n}')
  assert.equal(model.prettyArguments('不是 JSON'), '不是 JSON')
  assert.equal(model.formatDuration(250), '250 毫秒')
  assert.equal(model.formatDuration(2500), '2.5 秒')
})
