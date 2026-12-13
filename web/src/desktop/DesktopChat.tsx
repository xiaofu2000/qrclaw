import { ChartNoAxesColumn, ChevronDown, CodeXml, Lightbulb, PenLine, Plus, SlidersHorizontal } from 'lucide-react'
import { ChatPanel } from '../features/chat/ChatPanel'
import { Composer } from '../features/composer/Composer'
import { confirmAction } from './confirmAction'
import type { DesktopModel } from './useDesktop'

const prompts = [
  { label: '帮我写作', icon: PenLine, text: '给一款叫 QRClaw 的个人 AI 助手写一段简短、自然的产品介绍。' },
  { label: '头脑风暴', icon: Lightbulb, text: '给街角新开的咖啡店想几个好记的中文名字，店里有只橘猫。' },
  { label: '写代码', icon: CodeXml, text: '用 Python 写一个小函数，把列表里的重复项去掉，保留原来的顺序。' },
  { label: '分析数据', icon: ChartNoAxesColumn, text: '上周有 200 人注册，80 人完成首次对话。这周有 240 人注册，120 人完成首次对话。帮我分析变化。' },
]

/** 原型中的橘猫，问候区和每轮回复共享同一标记。 */
function Cat() {
  return <span className="cat" aria-hidden="true">
    <span className="catface"><b className="eye" /><b className="eye" /><b className="nose" /><b className="whisk" /><b className="whisk" /></span>
  </span>
}

/** 当前模型来自系统配置，修改入口定位到现有设置表单。 */
function ComposerTools({ model }: { model: DesktopModel }) {
  const name = model.settings.config?.llm.model
  return <>
    <button type="button" className="tools" aria-label="工具" aria-pressed={model.chat.planEnabled}
      onClick={event => model.setOverlay({ kind: 'tools', anchor: event.currentTarget.getBoundingClientRect() })}>
      <SlidersHorizontal /><span>{model.chat.planEnabled ? 'Plan 模式' : '工具'}</span>
    </button>
    <button type="button" className="picker" title={name ? '模型设置 · ' + name : '打开模型设置'} aria-label="打开模型设置"
      onClick={() => model.openSettings('llm')}>
      <span className="cut">{name || '模型设置'}</span><ChevronDown />
    </button>
  </>
}

/** 首页和对话页只切换排版，输入框保持挂载，发送后仍可连续输入。 */
export function DesktopChat({ model }: { model: DesktopModel }) {
  const { chat, home, page, overlay, setOverlay } = model
  const disabled = chat.loading || chat.creating || !chat.session
  return <main className={home ? 'desktop-chat home' : 'desktop-chat'} hidden={page !== 'chat'}>
    {!home && <ChatPanel sessionId={chat.activeId} timeline={chat.timeline}
      running={chat.running} streaming={chat.streaming} queued={chat.queued} loading={chat.loading} mutating={chat.mutating}
      visible={page === 'chat' && !overlay} unreadReplyId={chat.unreadReplyId} onReplyRead={chat.markReplyRead}
      onSelectSubAgent={id => { chat.selectSubAgent(id); setOverlay({ kind: 'inspector' }) }}
      onOpenMemory={model.openMemory} assistantAvatar={<Cat />} compressions={chat.stats.compressions.length}
      latestUserMessageId={chat.messages.filter(message => message.role === 'user').at(-1)?.uuid}
      onEditLatestMessage={chat.editLatestMessage} onConfirmDelete={confirmAction}
      onDeleteLatestMessage={chat.deleteLatestMessage} loadAttachment={chat.loadAttachment} />}
    <div className="dock">
      {home && <div className="hello"><Cat /><h1>今天想聊点什么？</h1></div>}
      {chat.error && <div className="chat-error" role="alert"><span>{chat.error}</span><button onClick={chat.refresh}>刷新会话</button></div>}
      <Composer value={chat.draft} onChange={chat.setDraft} onSend={chat.send} onStop={chat.stop} stopping={chat.cancelling}
        disabled={disabled || chat.running || chat.mutating} loading={disabled} running={chat.running}
        contextUsage={chat.contextUsage} compressionNotice={chat.compressionNotice} planEnabled={chat.planEnabled}
        onTogglePlan={chat.togglePlan} attachments={chat.attachments} onAddFiles={chat.addAttachments} onRemoveAttachment={chat.removeAttachment}
        attachmentIcon={<Plus />} inlineTools={<ComposerTools model={model} />} placeholder={home ? '给 QRClaw 发消息…' : '继续对话…'} />
      {home ? <div className="suggestions desktop-ui" aria-label="快捷问题">
        {prompts.map(({ label, icon: Icon, text }) => <button className="suggestion" key={label}
          disabled={disabled} onClick={() => model.choosePrompt(text)}><Icon />{label}</button>)}
      </div> : <div className="note">Enter 发送 · Shift + Enter 换行</div>}
    </div>
  </main>
}
