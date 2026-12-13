import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import {
  Blocks, Cable, Check, ListChecks, MessageSquare, Monitor, Moon, Pencil, Pin, PinOff, Sun, Trash2, X,
} from 'lucide-react'
import { InspectorPanel } from '../features/inspector/InspectorPanel'
import { SessionSearch } from '../features/search/SessionSearch'
import { ProjectPicker } from '../desktopExtras/ProjectPicker'
import type { DesktopModel } from './useDesktop'

type DialogProps = {
  title: string
  onClose: () => void
  anchor?: DOMRect
  drawer?: boolean
  children: ReactNode
}

/** 交给原生 dialog 管理焦点和 Esc。小菜单随触发按钮定位，窗口较小时向内收。 */
function Dialog({ title, onClose, children, anchor, drawer }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    const input = dialog.querySelector<HTMLInputElement>('input[type=search],input[type=text]')
    input?.focus()
    input?.select()
    /** 浮层优先向下展开，输入框上方有更多空间时改为向上。 */
    function place() {
      if (!anchor) return
      const { width, height } = dialog.getBoundingClientRect()
      const top = anchor.bottom + 6 + height <= window.innerHeight ? anchor.bottom + 6 : anchor.top - 6 - height
      dialog.style.left = Math.max(8, Math.min(anchor.left, window.innerWidth - width - 8)) + 'px'
      dialog.style.top = Math.max(8, Math.min(top, window.innerHeight - height - 8)) + 'px'
    }
    place()
    window.addEventListener('resize', place)
    return () => {
      window.removeEventListener('resize', place)
      dialog.close()
    }
  }, [anchor])
  return <dialog ref={ref} aria-label={title} className={anchor ? 'desk-menu desktop-ui' : drawer ? 'desk-drawer' : 'desk-dialog'}
    onCancel={onClose} onClick={event => {
      if (event.target !== event.currentTarget) return
      const rect = event.currentTarget.getBoundingClientRect()
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) onClose()
    }}>
    {!drawer && !anchor && <div className="dialogHead line desktop-ui">
      <h2>{title}</h2><button type="button" className="icon" aria-label="关闭" onClick={onClose}><X /></button>
    </div>}
    {children}
  </dialog>
}

/** 重命名使用局部草稿，关闭弹窗不会修改真实标题。 */
function RenameForm({ initial, save, cancel }: { initial: string; save: (title: string) => void; cancel: () => void }) {
  const [title, setTitle] = useState(initial)
  return <form className="desktop-ui" onSubmit={event => { event.preventDefault(); if (title.trim()) save(title.trim()) }}>
    <input type="text" aria-label="对话名称" value={title} maxLength={80} onChange={event => setTitle(event.target.value)} />
    <div className="line end"><button type="button" className="quiet" onClick={cancel}>取消</button>
      <button className="cta" type="submit" disabled={!title.trim()}>保存</button></div>
  </form>
}

const themes = [
  { id: 'system', label: '跟随系统', icon: Monitor },
  { id: 'light', label: '浅色', icon: Sun },
  { id: 'dark', label: '深色', icon: Moon },
] as const

/** 同时只挂载一个窗层，聊天与侧栏通过同一套菜单操作当前会话。 */
export function DesktopOverlays({ model }: { model: DesktopModel }) {
  const { overlay, chat, setOverlay, api, openChat, openSettings, workspaceId } = model
  if (!overlay) return null
  const close = () => setOverlay(null)
  switch (overlay.kind) {
    case 'projects':
      return <ProjectPicker workspaceId={workspaceId} conversations={chat.conversations} activeId={chat.activeId}
        onOpen={openChat} onClose={close} />
    case 'search':
      return <Dialog key={overlay.kind} title="搜索对话" onClose={close}>
        <SessionSearch api={api} workspaceId={workspaceId} activeId={chat.activeId} onSelect={openChat}>
          <div className="desktop-ui">
            {chat.conversations.map(item => <button className="option" key={item.id} onClick={() => openChat(item.id)}>
              <MessageSquare /><span className="cut">{item.title}</span>
            </button>)}
            {!chat.conversations.length && <p className="muted">还没有对话</p>}
          </div>
        </SessionSearch>
      </Dialog>
    case 'theme':
      return <Dialog key={overlay.kind} title="外观" onClose={close} anchor={overlay.anchor}>
        {themes.map(({ id, icon: Icon, label }) => <button key={id} className="option" aria-pressed={model.theme === id}
          onClick={() => { model.setTheme(id); close() }}><Icon /><span className="fill">{label}</span>{model.theme === id && <Check />}</button>)}
      </Dialog>
    case 'tools':
      return <Dialog key={overlay.kind} title="工具" onClose={close} anchor={overlay.anchor}>
        <button className="option" role="switch" aria-checked={chat.planEnabled} title="开启后允许自动拆分计划，下次发送生效"
          onClick={() => { chat.togglePlan(); close() }}><ListChecks /><span className="fill">Plan 模式</span>{chat.planEnabled && <Check />}</button>
        <button className="option" onClick={() => openSettings('mcp')}><Cable />MCP 工具</button>
        <button className="option" onClick={() => openSettings('skills')}><Blocks />已安装技能</button>
      </Dialog>
    case 'actions': {
      const { target } = overlay
      const pinned = model.pins.has(target.id)
      return <Dialog key={overlay.kind} title="对话选项" onClose={close} anchor={overlay.anchor}>
        <button className="option" onClick={() => model.togglePin(target.id)}>
          {pinned ? <><PinOff />取消置顶</> : <><Pin />置顶对话</>}
        </button>
        <button className="option" disabled={chat.mutatingIds.has(target.id)} onClick={() => setOverlay({ kind: 'rename', target })}>
          <Pencil />重命名
        </button>
        <button className="option danger" disabled={chat.runningIds.has(target.id) || chat.mutatingIds.has(target.id)}
          onClick={() => setOverlay({ kind: 'delete', target })}><Trash2 />删除对话</button>
      </Dialog>
    }
    case 'rename':
      return <Dialog key={overlay.kind} title="重命名" onClose={close}>
        <RenameForm initial={overlay.target.title} save={title => { void chat.renameConversation(overlay.target.id, title); close() }} cancel={close} />
      </Dialog>
    case 'delete':
      return <Dialog key={overlay.kind} title="删除对话" onClose={close}>
        <p>确定删除「{overlay.target.title}」及其中的全部消息吗？删除后无法恢复。</p>
        <div className="desktop-ui line end">
          <button className="quiet" onClick={close}>取消</button>
          <button className="cta red" onClick={() => { void chat.deleteConversation(overlay.target.id); close() }}>确认删除</button>
        </div>
      </Dialog>
    case 'inspector':
      return <Dialog key={overlay.kind} title="会话属性与子任务" onClose={close} drawer>
        <InspectorPanel api={api} session={chat.session} status={chat.status} queued={chat.queued} activity={chat.activity}
          planEnabled={chat.planEnabled} contextUsage={chat.contextUsage} cards={chat.cards} stats={chat.stats}
          selectedCard={chat.selectedCard} childSession={chat.childSession} childMessages={chat.childMessages}
          childStreaming={chat.childStreaming} onSelectSubAgent={chat.selectSubAgent} onMainAgent={() => chat.selectSubAgent(null)}
          onOpenMemory={model.openMemory} onClose={close} />
      </Dialog>
  }
}
