const { test } = require('node:test')
const assert = require('node:assert/strict')
const { loadModule, hookRuntime, collectNodes, textOf } = require('./helpers/load.cjs')

function makeStatus(overrides = {}) {
  return {
    now: '2026-11-28T10:00:00',
    scheduler_running: true,
    heartbeat: {
      enabled: true, interval: 3600, effective_interval: 3600, file: '/tmp/agents/default/HEARTBEAT.md',
      file_exists: true, has_tasks: true, running: false, last_run_at: null, next_run_at: '2026-11-28T11:00:00',
      history: [], ...(overrides.heartbeat || {}),
    },
    dream_schedule: {
      enabled: true, time: '03:00', next_run_at: '2026-11-29T03:00:00', last_date: '2026-11-28',
      last: { date: '2026-11-28', scheduled_for: '2026-11-28T03:00:00', at: '2026-11-28T03:00:01', status: 'skipped', dream_id: null, reason: '没有需要整理的会话（上次整理后没有新的对话）' },
      ...(overrides.dream_schedule || {}),
    },
  }
}

function fakeApi(statuses) {
  const calls = []
  return {
    calls,
    async request(path, init) {
      calls.push({ path, method: init?.method || 'GET' })
      if (path === '/v1/schedule/heartbeat/run') return { started: true, reason: '', status: statuses[0] }
      return statuses.length > 1 ? statuses.shift() : statuses[0]
    },
  }
}

/** 测试里不加载真实的 api.ts（里面有 import.meta），只替换用到的 jsonBody。 */
const apiMock = { jsonBody: (method, body) => ({ method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) }
const plain = value => JSON.parse(JSON.stringify(value))

function mountScheduleHook(api, timers) {
  const runtime = hookRuntime()
  const { useScheduleStatus } = loadModule('src/features/settings/useScheduleStatus.ts', {
    mocks: name => name === 'react' ? runtime.react : name.endsWith('lib/api') ? apiMock : undefined,
    globals: {
      AbortController,
      setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length },
      clearTimeout() {},
    },
  })
  let workspace = 'default'
  const render = () => runtime.render(() => useScheduleStatus(api, true, workspace, null))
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

test('定时任务状态：读取、立即执行心跳、执行中自动轮询、切换工作空间重新读取', async () => {
  const running = makeStatus({ heartbeat: { running: true } })
  const finished = makeStatus({ heartbeat: { last_run_at: '2026-11-28T10:00:05', history: [{ started_at: '2026-11-28T10:00:05', ended_at: '2026-11-28T10:00:09', status: 'done', tasks: ['检查测试'], result: '全部通过', reason: '', trigger: 'manual' }] } })
  const api = fakeApi([makeStatus(), running, finished])
  const timers = []
  const hook = mountScheduleHook(api, timers)
  let view = await hook.flush()
  assert.equal(view.status.heartbeat.next_run_at, '2026-11-28T11:00:00')
  assert.equal(api.calls[0].path, '/v1/schedule/status')

  await view.runHeartbeat()
  view = await hook.flush()
  assert.ok(api.calls.some(call => call.path === '/v1/schedule/heartbeat/run' && call.method === 'POST'))
  assert.match(view.notice, /后台开始执行/)
  assert.equal(view.status.heartbeat.running, true)
  assert.equal(timers.length, 1, '心跳执行中会安排下一次轮询')

  timers[0].fn()
  view = await hook.flush()
  assert.equal(view.status.heartbeat.history[0].result, '全部通过')

  const before = api.calls.length
  hook.setWorkspace('rea')
  await hook.flush()
  assert.equal(api.calls.length, before + 1, '切换工作空间后重新读取')
  hook.close()
})

test('定时任务状态：接口失败时给出中文提示', async () => {
  const api = { async request() { throw Object.assign(new Error('服务不可用'), { status: 500 }) } }
  const hook = mountScheduleHook(api, [])
  const view = await hook.flush()
  assert.match(view.error, /读取定时任务状态失败：服务不可用/)
  hook.close()
})

test('定时任务文字说明', () => {
  const fmt = loadModule('src/features/settings/scheduleFormat.ts')
  assert.equal(fmt.formatScheduleTime('2026-11-28T03:00:00'), '11-28 03:00')
  assert.equal(fmt.formatScheduleTime(null), '—')
  assert.equal(fmt.describeInterval(3600), '1 小时')
  assert.equal(fmt.describeInterval(5400), '1 小时 30 分')
  assert.equal(fmt.describeDreamRecord(null), '还没有触发过')
  assert.match(fmt.describeDreamRecord(makeStatus().dream_schedule.last), /跳过了：没有需要整理的会话/)
  const started = { status: 'started', at: '2026-11-28T03:00:01', dream_id: 'drm_1', reason: '', dream_status: 'completed' }
  assert.match(fmt.describeDreamRecord(started), /已发起整理（已完成，等你检查），到「记忆库 → 整理记忆」查看结果/)
  const overdue = { ...started, reason: '超过 48 小时没有整理，自动发起', dream_status: 'running' }
  assert.match(fmt.describeDreamRecord(overdue), /已发起整理（超过 48 小时没有整理，自动发起）（整理中）/)
})

test('设置页定时任务区块：显示状态并把开关和时间写进配置', async () => {
  const { ScheduleSection } = loadModule('src/features/settings/ScheduleSection.tsx')
  const patches = []
  const form = { heartbeatEnabled: true, heartbeatInterval: '3600', dreamScheduleEnabled: false, dreamScheduleTime: '03:00' }
  const schedule = { status: makeStatus(), loading: false, error: '', notice: '', starting: false, available: true, refresh() {}, async runHeartbeat() {} }
  const tree = ScheduleSection({ form, dirty: false, saving: false, updateForm: patch => patches.push(patch), saveConfig() {}, schedule })
  const nodes = collectNodes(tree)
  const text = textOf(tree)
  assert.ok(text.includes('定时任务') && text.includes('11-28 11:00'), '显示下次心跳时间')
  assert.ok(text.includes('不会自动生效'), '说明结果需要用户确认')
  assert.ok(text.includes('跳过了：没有需要整理的会话'), '显示跳过原因')
  const dreamToggle = nodes.find(n => n.type === 'input' && n.props.type === 'checkbox' && n.props.checked === false)
  dreamToggle.props.onChange({ target: { checked: true } })
  nodes.find(n => n.type === 'input' && n.props.type === 'time').props.onChange({ target: { value: '04:30' } })
  assert.deepEqual(plain(patches), [{ dreamScheduleEnabled: true }, { dreamScheduleTime: '04:30' }])
})

test('保存配置时带上心跳与定时整理的设置', async () => {
  const runtime = hookRuntime()
  const patches = []
  const cfg = {
    has_api_key: false, api_key_masked: '', env_overrides_active: [],
    llm: { provider: 'litellm', model: 'gpt-4o', base_url: '', api_base: '', proxy_url: '', max_tokens: 485000, has_api_key: false, api_key_masked: '' },
    agent: { name: 'QRClaw', max_iterations: 100, plan_enabled: false, max_concurrent_runs: 4 },
    compress: { threshold_ratio: 0.9, recent_max_tokens: null },
    memory: { init_threshold: 5000, update_interval: 5000, min_turns: 3, idle_seconds: 120, cooldown_seconds: 300, dream_schedule_enabled: false, dream_schedule_time: '03:00' },
    search: { has_tavily_api_key: false, tavily_api_key_masked: '' },
    heartbeat: { enabled: true, interval: 3600 },
    mcp: { enabled: null, active: false, servers: [] },
  }
  const api = {
    setWorkspace() {},
    async getSystemConfig() { return structuredClone(cfg) },
    async updateSystemConfig(patch) { patches.push(patch); return structuredClone(cfg) },
    async getMcpStatus() { return { enabled: false, configured_enabled: null, status: 'disabled', error: null, total_servers: 0, connected_servers: 0, total_tools: 0, servers: [] } },
    async listWorkspaces() { return { active_workspace: 'default', workspaces: [] } },
    async listSkills() { return [] },
  }
  const { useSettingsWorkspace } = loadModule('src/features/settings/useSettingsWorkspace.ts', { mocks: { react: runtime.react }, globals: { AbortController } })
  const render = () => runtime.render(() => useSettingsWorkspace(api, true))
  render()
  for (let i = 0; i < 4; i++) { await new Promise(resolve => setImmediate(resolve)); render() }
  let view = render()
  assert.equal(view.form.heartbeatEnabled, true)
  assert.equal(view.form.dreamScheduleTime, '03:00')
  view.updateForm({ heartbeatEnabled: false, heartbeatInterval: '7200', dreamScheduleEnabled: true, dreamScheduleTime: '04:30' })
  view = render()
  await view.saveConfig()
  assert.deepEqual(plain(patches[0].heartbeat), { enabled: false, interval: 7200 })
  assert.equal(patches[0].memory.dream_schedule_enabled, true)
  assert.equal(patches[0].memory.dream_schedule_time, '04:30')
  runtime.close()
})
