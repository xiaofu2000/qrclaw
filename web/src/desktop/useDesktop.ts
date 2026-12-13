import { useEffect, useEffectEvent, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useChatWorkspace } from '../features/chat/useChatWorkspace'
import { useSettingsWorkspace } from '../features/settings/useSettingsWorkspace'
import { useScheduleStatus } from '../features/settings/useScheduleStatus'
import { createApiClient } from '../lib/api'
import type { Conversation } from '../lib/types'

type Theme = 'system' | 'light' | 'dark'
type Page = 'chat' | 'settings' | 'memory' | 'inbox'
type SettingsSection = 'workspaces' | 'llm' | 'skills' | 'mcp'
type Overlay =
  | { kind: 'search' | 'projects' | 'inspector' }
  | { kind: 'tools' | 'theme'; anchor: DOMRect }
  | { kind: 'actions'; anchor: DOMRect; target: Conversation }
  | { kind: 'delete' | 'rename'; target: Conversation }

export type DesktopModel = ReturnType<typeof useDesktop>
export type DesktopSettings = ReturnType<typeof useSettingsWorkspace>

/** 外观随系统变化，只有明确选择了深浅色时覆盖系统值。 */
function loadTheme(): Theme {
  try {
    const value = localStorage.getItem('qrclaw.desktop.theme')
    if (value === 'light' || value === 'dark') return value
  } catch { /* 无法读取时使用系统外观。 */ }
  return 'system'
}

/** 每个工作空间独立保存置顶列表，损坏的浏览器数据不影响打开会话。 */
function loadPins(key: string): Set<string> {
  try {
    const ids: unknown = JSON.parse(localStorage.getItem(key) ?? '[]')
    if (Array.isArray(ids)) return new Set(ids.filter(id => typeof id === 'string'))
  } catch { /* 本次从空列表开始。 */ }
  return new Set()
}

/** 分组只改变展示顺序，保留各组原有的最近更新时间顺序。 */
export function groupHistory(conversations: Conversation[], pins: Set<string>) {
  return [
    { title: '置顶', items: conversations.filter(item => pins.has(item.id)) },
    { title: '最近对话', items: conversations.filter(item => !pins.has(item.id)) },
  ].filter(group => group.items.length > 0)
}

/** 菜单和键盘共用同一组动作，防止系统同时把同一次按键送到网页和原生菜单。 */
export function useDesktopCommands(actions: Record<'new-chat' | 'search' | 'settings', () => void>) {
  type Command = keyof typeof actions
  const last = useRef<{ command: Command; time: number } | null>(null)
  const dispatch = useEffectEvent((command: Command) => {
    // 删除操作等待用户决定时不能切换目标会话。
    if (document.querySelector('dialog.qr-confirm[open]')) return
    const time = performance.now()
    if (last.current?.command === command && time - last.current.time < 180) return
    last.current = { command, time }
    actions[command]()
  })
  useEffect(() => {
    /** 保留输入法的组合键和带 Shift、Option 的系统快捷键。 */
    function keydown(event: KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.shiftKey || !(event.metaKey || event.ctrlKey)) return
      const key = event.key.toLowerCase()
      const command = key === 'n' ? 'new-chat' : key === 'k' ? 'search' : key === ',' ? 'settings' : null
      if (command) {
        event.preventDefault()
        if (!event.repeat) dispatch(command)
      }
    }
    const create = () => dispatch('new-chat')
    const search = () => dispatch('search')
    const settings = () => dispatch('settings')
    window.addEventListener('keydown', keydown)
    window.addEventListener('qrclaw:new-chat', create)
    window.addEventListener('qrclaw:search', search)
    window.addEventListener('qrclaw:settings', settings)
    return () => {
      window.removeEventListener('keydown', keydown)
      window.removeEventListener('qrclaw:new-chat', create)
      window.removeEventListener('qrclaw:search', search)
      window.removeEventListener('qrclaw:settings', settings)
    }
  }, [])
}

/** 设置负责切换空间，聊天请求则固定使用打开时的工作空间，避免迟到的响应串到新空间。 */
export function useDesktopSettings() {
  const api = useMemo(() => createApiClient(), [])
  return useSettingsWorkspace(api, true)
}

/** 桌面工作区只维护导航和外观，聊天流、设置表单和附件仍由原有业务模块维护。 */
export function useDesktop(settings: DesktopSettings) {
  // 只有原生窗口才占用系统按钮的空间，同一台 Mac 上的普通浏览器不留空。
  const macTitleBar = '__QRCLAW_MAC_TITLEBAR__' in window
  const workspaceId = settings.activeWorkspace
  const api = useMemo(() => {
    const client = createApiClient()
    client.setWorkspace(workspaceId)
    return client
  }, [workspaceId])
  const [page, setPage] = useState<Page>('chat')
  const [section, setSection] = useState<SettingsSection>()
  const [memoryPage, setMemoryPage] = useState<string>()
  const [overlay, setOverlay] = useState<Overlay | null>(null)
  const [theme, setTheme] = useState(loadTheme)
  const [sidebar, setSidebar] = useState(() => window.innerWidth > 735)
  const schedule = useScheduleStatus(api, page === 'settings', workspaceId, settings.config)
  const chat = useChatWorkspace(api)
  const active = chat.conversations.find(item => item.id === chat.activeId)
  const home = !chat.timeline.length && !chat.running && !chat.loading
  const pinsKey = 'qrclaw.desktop.pins.' + workspaceId
  const [pins, setPins] = useState(() => loadPins(pinsKey))
  const groups = useMemo(() => groupHistory(chat.conversations, pins), [chat.conversations, pins])

  useLayoutEffect(() => {
    document.documentElement.dataset.theme = theme
    try { localStorage.setItem('qrclaw.desktop.theme', theme) }
    catch { console.warn('无法保存桌面外观偏好。') }
  }, [theme])

  useEffect(() => {
    const narrow = window.matchMedia('(max-width: 735px)')
    const resize = () => setSidebar(!narrow.matches)
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.isComposing && narrow.matches && !overlay) setSidebar(false)
    }
    narrow.addEventListener('change', resize)
    window.addEventListener('keydown', escape)
    return () => {
      narrow.removeEventListener('change', resize)
      window.removeEventListener('keydown', escape)
    }
  }, [overlay])

  useLayoutEffect(() => {
    if (page !== 'settings' || settings.loading) return
    const target = section ? document.getElementById('settings-' + section) : null
    if (target) target.scrollIntoView({ block: 'start' })
    else document.querySelector('.settings-body')?.scrollTo(0, 0)
  }, [page, section, settings.loading])

  /** 小窗口在选择目标后自动收起导航，宽屏保留用户的折叠选择。 */
  function navigate(next: Page) {
    setOverlay(null)
    setPage(next)
    if (window.innerWidth <= 735) setSidebar(false)
  }

  /** 进入设置时读取服务端现状，未保存的修改由设置模块保留。 */
  function openSettings(section?: SettingsSection) {
    setSection(section)
    navigate('settings')
    settings.refresh()
  }

  /** 切换会话时保留各自草稿和正在运行的请求。 */
  function openChat(id?: string) {
    navigate('chat')
    if (id) void chat.loadConversation(id)
  }

  /** 已有空白会话时复用它，不创建重复空记录。 */
  async function newChat() {
    openChat()
    await chat.newConversation()
    requestAnimationFrame(() => document.getElementById('message-input')?.focus())
  }

  /** 记忆引用可直接跳到目标页。 */
  function openMemory(name?: string) {
    setMemoryPage(name)
    navigate('memory')
  }

  /** 点击建议只填入草稿，用户可调整后再发送。 */
  function choosePrompt(prompt: string) {
    chat.setDraft(prompt)
    document.getElementById('message-input')?.focus()
  }

  /** 按当前列表整理失效 ID，切换空间后不会沿用旧空间的置顶。 */
  function togglePin(id: string) {
    const next = new Set(chat.conversations.filter(item => pins.has(item.id)).map(item => item.id))
    if (pins.has(id)) next.delete(id)
    else next.add(id)
    setPins(next)
    try { localStorage.setItem(pinsKey, JSON.stringify([...next])) }
    catch { console.warn('无法保存置顶列表，本次打开期间仍可使用。') }
    setOverlay(null)
  }

  useDesktopCommands({
    'new-chat': newChat,
    search: () => setOverlay({ kind: 'search' }),
    settings: () => openSettings(),
  })

  return {
    api, chat, settings, schedule, workspaceId, active, home, pins, groups, togglePin,
    macTitleBar, theme, setTheme, sidebar, setSidebar, overlay, setOverlay, page, navigate, memoryPage,
    newChat, openChat, openMemory, openSettings, choosePrompt,
  }
}
