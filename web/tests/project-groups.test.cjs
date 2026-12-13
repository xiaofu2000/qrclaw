const { test } = require('node:test')
const assert = require('node:assert/strict')
const { hookRuntime, loadModule } = require('./helpers/load.cjs')

/** 模拟本地存储，直接驱动桌面项目 ViewModel。 */
function mount(workspace, storage = new Map()) {
  const runtime = hookRuntime()
  const localStorage = { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) }
  const { useProjects } = loadModule('src/desktop/useProjects.ts', {
    mocks: { react: runtime.react }, globals: { localStorage },
  })
  const chats = [{ id: 'a', title: '设计草案' }, { id: 'b', title: '周报' }]
  return (list = chats) => runtime.render(() => useProjects(workspace, list))
}

test('分组按工作空间隔离，改名和移除引用不修改对话，不把标题写进存储', () => {
  const storage = new Map()
  const render = mount('one', storage)
  assert.ok(render().saveName('项目一'))
  render().toggle('a')
  render().toggle('b')
  assert.equal(render().projects[0].count, 2)
  render().toggle('a')
  assert.ok(render().saveName('新名称'))
  assert.equal(render().projects[0].count, 1)
  assert.equal(render([]).projects[0].count, 0)
  assert.equal(mount('two', storage)().projects.length, 0)
  assert.ok(!JSON.stringify([...storage]).includes('周报'))
  const restored = mount('one', storage)
  restored().open('新名称')
  assert.ok(restored().members.has('b'))
  restored().setQuery('设计')
  assert.equal(restored().visible[0].id, 'a')
  restored().remove()
  assert.equal(restored().projects.length, 0)
  assert.equal(restored().visible.length, 2)
})

test('空项目名、重名以及损坏的本地列表均不会覆盖已保存项目', () => {
  const storage = new Map()
  const render = mount('one', storage)
  assert.equal(render().saveName('   '), false)
  render().saveName('记录')
  render().open('')
  assert.equal(render().saveName(' 记录 '), false)
  assert.match(render().error, /已被使用/)
  const key = [...storage.keys()][0]
  storage.set(key, '{')
  const invalid = mount('one', storage)
  assert.equal(invalid().saveName('覆盖'), false)
  assert.equal(storage.get(key), '{')
  assert.match(invalid().error, /无法读取/)
})
