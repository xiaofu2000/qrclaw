const { test } = require('node:test')
const assert = require('node:assert/strict')
const { collectNodes, hookRuntime, loadModule } = require('./helpers/load.cjs')

/** 使用隔离浏览器偏好和事件目标驱动桌面 ViewModel，业务请求由各模块自己的测试覆盖。 */
function desktopHarness(storage = new Map()) {
  const window = new EventTarget()
  window.innerWidth = 1100
  window.matchMedia = () => new EventTarget()
  const scopes = []
  const runtime = hookRuntime()
  let now = 0
  let confirming = false
  const { useDesktop, useDesktopCommands } = loadModule('src/desktop/useDesktop.ts', {
    mocks: {
      react: { ...runtime.react, useEffectEvent: fn => fn },
      '../lib/api': { createApiClient: () => ({ setWorkspace: id => scopes.push(id) }) },
      '../features/settings/useSettingsWorkspace': {},
      '../features/settings/useScheduleStatus': { useScheduleStatus: () => ({}) },
      '../features/chat/useChatWorkspace': { useChatWorkspace: () => ({
        timeline: [], conversations: [{ id: 'a' }, { id: 'b' }, { id: 'c' }],
      }) },
    },
    globals: {
      window, document: { documentElement: { dataset: {} }, querySelector: () => confirming ? {} : null }, performance: { now: () => now },
      localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) },
    },
  })
  return {
    storage, scopes, window,
    render: workspace => runtime.render(() => useDesktop({ activeWorkspace: workspace })),
    commands: handlers => runtime.render(() => useDesktopCommands(handlers)),
    advance: ms => { now += ms },
    setConfirming: value => { confirming = value },
    close: runtime.close,
  }
}

test('普通网页不留窗口按钮的位置，原生 Mac 顶栏在折叠侧栏后仍然生效', () => {
  const browser = desktopHarness()
  const plain = browser.render('default')
  assert.equal(plain.macTitleBar, false)
  assert.doesNotMatch(renderWindow(plain), /mac-titlebar|data-tauri-drag-region/)
  browser.close()

  const native = desktopHarness()
  native.window.__QRCLAW_MAC_TITLEBAR__ = true
  const model = native.render('default')
  assert.equal(model.macTitleBar, true)
  const html = renderWindow(model)
  assert.match(html, /class="railhead line" data-tauri-drag-region="deep"/)
  assert.match(html, /<header [^>]*data-tauri-drag-region="deep"/)
  assert.doesNotMatch(html, /<button [^>]*data-tauri-drag-region/)
  model.setSidebar(false)
  const collapsed = native.render('default')
  assert.equal(collapsed.sidebar, false)
  assert.equal(collapsed.macTitleBar, true)
  assert.match(renderWindow(collapsed), /class="mac-titlebar".*aria-label="展开侧边栏"/)
  native.close()
})

/** 渲染真实桌面侧栏与顶栏，省略不参与窗口布局的功能页。 */
function renderWindow(model) {
  const { createElement } = require('react')
  const { renderToStaticMarkup } = require('react-dom/server')
  const { default: DesktopApp } = loadModule('src/desktop/DesktopApp.tsx', {
    globals: { navigator: { platform: 'MacIntel' } },
    mocks: {
      './useDesktop': {
        useDesktopSettings: () => ({ workspaces: ['default'] }),
        useDesktop: () => ({ ...model, chat: { ...model.chat, runningIds: new Set(), unreadIds: new Set() } }),
      },
      './DesktopChat': { DesktopChat: () => null },
      './DesktopOverlays': { DesktopOverlays: () => null },
      '../features/inbox/InboxView': { InboxView: () => null },
      '../features/settings/SettingsView': { SettingsPanel: () => null },
      '../features/memory/MemoryPanel': { MemoryWorkspace: () => null },
    },
  })
  return renderToStaticMarkup(createElement(DesktopApp))
}

test('桌面会话置顶按工作空间存储，重建时恢复置顶，保持最近对话的原有顺序', () => {
  const view = desktopHarness()
  view.storage.set('qrclaw.desktop.pins.test', '损坏的数据')
  view.storage.set('qrclaw.desktop.pins.other', '["c"]')
  view.render('test').togglePin('b')
  const model = view.render('test')
  assert.deepEqual(view.scopes, ['test'])
  assert.deepEqual([...model.groups[0].items].map(item => item.id), ['b'])
  assert.deepEqual([...model.groups[1].items].map(item => item.id), ['a', 'c'])
  assert.equal(view.storage.get('qrclaw.desktop.pins.test'), '["b"]')
  assert.equal(view.storage.get('qrclaw.desktop.pins.other'), '["c"]')
  view.close()
  const other = desktopHarness(view.storage)
  assert.deepEqual([...other.render('other').pins], ['c'])
  other.close()
  const reopened = desktopHarness(view.storage)
  assert.deepEqual([...reopened.render('test').pins], ['b'])
  reopened.close()
})

test('键盘和原生菜单同时触发时只新建一次，保留输入法和系统组合键，关闭后解除监听', () => {
  const view = desktopHarness()
  const calls = []
  view.commands({
    'new-chat': () => calls.push('新建'),
    search: () => calls.push('搜索'),
    settings: () => calls.push('设置'),
  })
  const press = (key, extra = {}) => view.window.dispatchEvent(Object.assign(new Event('keydown', { cancelable: true }),
    { key, metaKey: true, ...extra }))
  assert.equal(press('n'), false)
  view.window.dispatchEvent(new Event('qrclaw:new-chat'))
  view.advance(300)
  view.window.dispatchEvent(new Event('qrclaw:new-chat'))
  assert.equal(press('k', { isComposing: true }), true)
  assert.equal(press(',', { altKey: true }), true)
  view.setConfirming(true)
  view.window.dispatchEvent(new Event('qrclaw:settings'))
  view.setConfirming(false)
  view.window.dispatchEvent(new Event('qrclaw:search'))
  assert.equal(press(','), false)
  view.close()
  view.window.dispatchEvent(new Event('qrclaw:search'))
  assert.deepEqual(calls, ['新建', '新建', '搜索', '设置'])
})

test('桌面工具区复用附件与输入，默认 WebUI 保留 Plan 工具栏', () => {
  const runtime = hookRuntime()
  const { Composer } = loadModule('src/features/composer/Composer.tsx', { mocks: { react: runtime.react } })
  const render = props => collectNodes(runtime.render(() => Composer({ value: '', onAddFiles() {}, ...props })))
  const standard = render({})
  assert.ok(standard.find(node => node.props.className === 'composer-toolbar'))
  const custom = render({ inlineTools: { type: 'button', props: { children: '工具' } }, placeholder: '给 QRClaw 发消息…' })
  assert.equal(custom.find(node => node.type === 'textarea').props.placeholder, '给 QRClaw 发消息…')
  assert.ok(custom.find(node => node.props.children === '工具'))
  assert.ok(custom.find(node => node.props.type === 'file'))
  assert.equal(custom.some(node => node.props.className === 'composer-toolbar'), false)
  runtime.close()
})
