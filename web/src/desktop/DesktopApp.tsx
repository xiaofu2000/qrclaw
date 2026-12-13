import {
  ArrowLeft, Blocks, Brain, ChevronDown, Ellipsis, FolderClosed, Inbox, LoaderCircle,
  Moon, PanelLeft, PanelRight, Pin, Plus, Search, Settings, SquarePen, Sun,
} from 'lucide-react'
import { InboxView } from '../features/inbox/InboxView'
import { MemoryWorkspace } from '../features/memory/MemoryPanel'
import { SettingsPanel } from '../features/settings/SettingsView'
import { DesktopChat } from './DesktopChat'
import { DesktopOverlays } from './DesktopOverlays'
import { useDesktop, useDesktopSettings, type DesktopModel, type DesktopSettings } from './useDesktop'
import './desktop.css'

/** 显示置顶、最近会话和工作空间入口，运行中的会话可在后台继续执行。 */
function Navigation({ model }: { model: DesktopModel }) {
  const { chat, sidebar, setSidebar, page, setOverlay, groups, openChat, openSettings } = model
  const modifier = navigator.platform.startsWith('Mac') ? '⌘' : 'Ctrl'
  const count = new Set([...chat.unreadIds, ...chat.runningIds]).size
  return <aside className="rail desktop-ui" aria-label="侧边栏" hidden={!sidebar}>
    <div className="railhead line" data-tauri-drag-region={model.macTitleBar ? 'deep' : undefined}>
      <button className="icon" aria-label="收起侧边栏" title="收起侧边栏" onClick={() => setSidebar(false)}><PanelLeft /></button>
    </div>
    <nav className="topnav" aria-label="工作空间">
      <button className="navrow" disabled={chat.creating} onClick={model.newChat}>
        <span className="plusdot"><Plus /></span><span className="newlabel">新建对话</span><span className="hotkey">{modifier} N</span>
      </button>
      <button className="navrow" onClick={() => setOverlay({ kind: 'search' })}><Search />搜索对话<span className="hotkey">{modifier} K</span></button>
      <button className="navrow" onClick={() => setOverlay({ kind: 'projects' })}><FolderClosed />项目</button>
      <button className="navrow" onClick={() => model.openMemory()}><Brain />记忆</button>
      <button className="navrow" onClick={() => openSettings('skills')}><Blocks />技能</button>
      <button className="navrow" onClick={() => model.navigate('inbox')}><Inbox />收件箱{count > 0 && <span className="count">{count}</span>}</button>
    </nav>
    <div className="navlist">
      {groups.map(group => <div key={group.title}>
        <div className="subhead">{group.title}</div>
        {group.items.map(item => {
          const current = page === 'chat' && chat.activeId === item.id
          return <div key={item.id} className={current ? 'chatrow chosen' : 'chatrow'}>
            <button className="rowtitle" title={item.title} aria-current={current ? 'page' : undefined} onClick={() => openChat(item.id)}>
              <span className="cut">{item.title}</span>
              {chat.runningIds.has(item.id) ? <LoaderCircle className="tiny spin" aria-label="运行中" /> :
                chat.unreadIds.has(item.id) && <span className="unread" aria-label="未读" />}
            </button>
            <button className="dots" title="对话选项" aria-label={'对话选项 ' + item.title}
              onClick={event => setOverlay({ kind: 'actions', target: item, anchor: event.currentTarget.getBoundingClientRect() })}>
              {model.pins.has(item.id) ? <Pin /> : <Ellipsis />}
            </button>
          </div>
        })}
      </div>)}
    </div>
    <div className="railfoot line">
      <button className="profile" title="管理工作空间" onClick={() => openSettings('workspaces')}>
        <span className="portrait" aria-hidden="true" /><span className="identity"><b className="cut">{model.workspaceId}</b><small>当前工作空间</small></span>
      </button>
      <button className="icon" aria-label="设置" title={'设置 ' + modifier + ' ,'} onClick={() => openSettings()}><Settings /></button>
    </div>
  </aside>
}

/** macOS 的空白区域可拖动窗口；按钮和菜单保留原有点击行为。 */
function Header({ model }: { model: DesktopModel }) {
  const { sidebar, page, active, home, setOverlay } = model
  return <header className="bar line desktop-ui" data-tauri-drag-region={model.macTitleBar ? 'deep' : undefined}>
    {!sidebar && <button className="icon" aria-label="展开侧边栏" title="展开侧边栏" onClick={() => model.setSidebar(true)}><PanelLeft /></button>}
    <div className="fill line">
      {page !== 'chat' ? <button className="threadTitle" onClick={() => model.openChat()}><ArrowLeft />返回对话</button> :
        active && !home ? <button className="threadTitle"
          onClick={event => setOverlay({ kind: 'actions', target: active, anchor: event.currentTarget.getBoundingClientRect() })}>
          <span className="cut">{active.title}</span><ChevronDown className="tiny" />
        </button> : <span className="brand">QRClaw</span>}
    </div>
    {!sidebar && <button className="icon" aria-label="新建对话" title="新建对话" onClick={model.newChat}><SquarePen /></button>}
    <button className="icon" aria-label="切换外观" title="切换外观"
      onClick={event => setOverlay({ kind: 'theme', anchor: event.currentTarget.getBoundingClientRect() })}>
      {model.theme === 'dark' ? <Sun /> : <Moon />}
    </button>
    {page === 'chat' && <button className="icon" title="会话属性与子任务" aria-label="会话属性与子任务"
      onClick={() => setOverlay({ kind: 'inspector' })}><PanelRight /></button>}
  </header>
}

/** 隐藏其他页面时保留聊天滚动位置、待上传的附件和未保存的设置。 */
function DesktopWindow({ settings }: { settings: DesktopSettings }) {
  const model = useDesktop(settings)
  const { page, chat, api, openChat } = model
  return <div id="qrclaw-studio" className={model.macTitleBar ? 'mac-titlebar' : undefined}>
    {model.sidebar && <button className="mask" aria-label="关闭导航" onClick={() => model.setSidebar(false)} />}
    <Navigation model={model} />
    <div className="body">
      <Header model={model} />
      <DesktopChat model={model} />
      <MemoryWorkspace api={api} visible={page === 'memory'} activityKey={chat.runningIds.size}
        focusPage={model.memoryPage} onOpenSession={openChat} />
      <div className="settings-workspace" role="main" aria-label="系统设置与工作空间管理" hidden={page !== 'settings'}>
        <SettingsPanel model={model.settings} schedule={model.schedule} />
      </div>
      {page === 'inbox' && <InboxView activeId={chat.activeId} conversations={chat.conversations}
        runningIds={chat.runningIds} unreadIds={chat.unreadIds} onOpen={openChat} />}
    </div>
    <DesktopOverlays model={model} />
  </div>
}

/** 工作空间变更时同时重建聊天、记忆和侧栏，隔离同名会话及其附件草稿。 */
export default function DesktopApp() {
  const settings = useDesktopSettings()
  if (!settings.workspaces.length && !settings.config && !settings.error) {
    return <div id="qrclaw-studio"><div role="status" className="desktop-loading">正在载入工作空间…</div></div>
  }
  return <DesktopWindow key={settings.activeWorkspace} settings={settings} />
}
