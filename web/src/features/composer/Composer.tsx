import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { ClipboardEvent, DragEvent, ReactNode } from 'react'
import { AlertCircle, ArrowUp, FileText, LoaderCircle, Paperclip, Square, X } from 'lucide-react'
import { attachmentBlocker, formatFileSize, objectUrl, revokeObjectUrl, type DraftAttachment } from './attachments'

/** 只在草稿缩略图可见期间持有地址，重新打开草稿时从原文件生成新地址。 */
function DraftImage({ file }: { file: Blob }) {
  const [url, setUrl] = useState<string>()
  useEffect(() => {
    const preview = objectUrl(file)
    setUrl(preview)
    return () => revokeObjectUrl(preview)
  }, [file])
  return url ? <img src={url} alt="" /> : <span className="attachment-chip-icon"><FileText size={16} /></span>
}

type ComposerProps = {
  /** 自定义输入框内的工具区时，保留附件、输入和发送的全部交互。 */
  inlineTools?: ReactNode
  attachmentIcon?: ReactNode
  placeholder?: string
  value: string
  onChange: (value: string) => void
  onSend: (content: string) => void | Promise<void>
  onStop?: () => void
  stopping?: boolean
  disabled: boolean
  loading: boolean
  running: boolean
  planEnabled: boolean
  onTogglePlan: () => void
  contextUsage: { label: string; percent: number; description: string } | null
  compressionNotice: { state?: string; message: string } | null
  /** 当前会话输入框里的附件；不传 onAddFiles 时不显示添加入口。 */
  attachments?: DraftAttachment[]
  onAddFiles?: (files: File[]) => void
  onRemoveAttachment?: (localId: string) => void
}

/** 拖动的内容里有文件（而不是选中的文字）。 */
function hasFiles(event: DragEvent<HTMLElement>) {
  return Array.from(event.dataTransfer?.types ?? []).includes('Files')
}

/** 输入从单行开始增高，发送同排，执行模式和上下文位于下方工具行；附件可点回形针选择、拖入或粘贴图片。 */
export function Composer({ value, onChange, onSend, onStop, stopping = false, disabled, loading, running, planEnabled, onTogglePlan,
  contextUsage, compressionNotice, attachments = [], onAddFiles, onRemoveAttachment, inlineTools, attachmentIcon, placeholder }: ComposerProps) {
  const inputRef = useRef<HTMLTextAreaElement>(null)
  const fileRef = useRef<HTMLInputElement>(null)
  useLayoutEffect(() => {
    const input = inputRef.current
    if (input) {
      input.style.height = 'auto'
      input.style.height = `${Math.min(input.scrollHeight, 180)}px`
    }
  }, [value])
  const blocker = attachmentBlocker(attachments, Boolean(value.trim()))
  const canAttach = Boolean(onAddFiles) && !loading

  /** 保留运行中禁发及空内容保护，中文输入法的确认键不触发提交；附件上传中或失败时也不提交。 */
  function submit() {
    if (!disabled && value.trim() && !blocker) void onSend(value.trim())
  }

  function addFiles(list: ArrayLike<File> | null | undefined) {
    const files = Array.from(list ?? [])
    if (files.length && canAttach) onAddFiles?.(files)
  }

  /** 剪贴板里只有文件（如截图），或文字只是这些文件的名字（从访达复制文件）时作为附件；带其他文字时照常粘贴文字。 */
  function paste(event: ClipboardEvent<HTMLTextAreaElement>) {
    const files = Array.from(event.clipboardData?.files ?? [])
    if (!files.length || !canAttach) return
    const names = new Set(files.map(file => file.name))
    const lines = event.clipboardData.getData('text/plain').split(/\r?\n/).map(line => line.trim()).filter(Boolean)
    if (!lines.every(line => names.has(line))) return
    event.preventDefault()
    addFiles(files)
  }

  return (
    <form className="composer" onSubmit={event => { event.preventDefault(); submit() }}
      onDragOver={event => {
        if (!canAttach || !hasFiles(event)) return
        event.preventDefault()
        event.currentTarget.classList.add('dragging')
      }}
      onDragLeave={event => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) event.currentTarget.classList.remove('dragging')
      }}
      onDrop={event => {
        event.currentTarget.classList.remove('dragging')
        if (!canAttach || !event.dataTransfer?.files.length) return
        event.preventDefault()
        addFiles(event.dataTransfer.files)
      }}>
      {compressionNotice && <div className={`compression-notice ${compressionNotice.state}`} role="status">
        {compressionNotice.state === 'started' && <LoaderCircle size={14} className="spin" />}
        <span>{compressionNotice.message}</span>
      </div>}
      {attachments.length > 0 && <ul className="composer-attachments" aria-label="已选附件">
        {attachments.map(item => <li key={item.localId} className={`attachment-chip ${item.status}`} title={item.error ?? item.name}>
          {item.previewFile && item.status !== 'error' ? <DraftImage file={item.previewFile} />
            : <span className="attachment-chip-icon" aria-hidden="true">{item.status === 'error' ? <AlertCircle size={16} /> : <FileText size={16} />}</span>}
          <span className="attachment-chip-text">
            <strong>{item.name}</strong>
            <span role={item.status === 'error' ? 'alert' : undefined}>
              {item.status === 'uploading' ? '上传中…' : item.status === 'error' ? item.error : formatFileSize(item.size)}
            </span>
          </span>
          {item.status === 'uploading' && <LoaderCircle size={14} className="spin" aria-hidden="true" />}
          <button type="button" className="attachment-remove" aria-label={`移除附件 ${item.name}`} title="移除附件"
            onClick={() => onRemoveAttachment?.(item.localId)}><X size={14} /></button>
        </li>)}
      </ul>}
      {blocker && <p className="attachment-hint" role="status">{blocker}</p>}
      <div className="composer-box">
        {onAddFiles && <>
          <input ref={fileRef} type="file" multiple hidden tabIndex={-1} aria-hidden="true"
            onChange={event => { addFiles(event.target.files); event.target.value = '' }} />
          <button className="attach-button" type="button" disabled={!canAttach} aria-label="添加附件"
            title="添加图片或文本文件（也可以拖入或粘贴图片）" onClick={() => fileRef.current?.click()}>
            {attachmentIcon ?? <Paperclip size={18} />}
          </button>
        </>}
        <label className="sr-only" htmlFor="message-input">消息</label>
        <textarea id="message-input" ref={inputRef} value={value} onChange={event => onChange(event.target.value)}
          placeholder={running ? '可以先写下下一条消息…' : placeholder ?? '描述任务，或接着聊…'} rows={1} disabled={loading}
          onPaste={paste}
          onKeyDown={event => {
            if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.nativeEvent.keyCode !== 229) {
              event.preventDefault()
              submit()
            }
          }} />
        {inlineTools}
        {running && onStop && (
          <button className="stop-button" type="button" onClick={onStop} disabled={stopping}
            aria-label={stopping ? '正在停止' : '停止任务'} title={stopping ? '正在停止当前任务' : '停止当前任务'}>
            {stopping ? <LoaderCircle size={18} className="spin" /> : <Square size={16} fill="currentColor" />}
          </button>
        )}
        <button className="send-button" type="submit" disabled={disabled || !value.trim() || Boolean(blocker)} aria-label={running ? '任务处理中' : '发送消息'} title={running ? '等待当前任务完成' : blocker || '发送消息'}>
          {running ? <LoaderCircle size={20} className="spin" /> : <ArrowUp size={20} />}
        </button>
      </div>
      {!inlineTools && <div className="composer-toolbar">
        <button type="button" className="plan-switch" role="switch" aria-label="启用 Plan 模式"
          aria-checked={planEnabled} disabled={disabled} onClick={onTogglePlan}
          title="开启后允许自动拆分计划；关闭后直接执行。下次发送生效。">
          <span className="switch-track" aria-hidden="true"><span /></span>Plan 模式
        </button>
        {contextUsage && <div className="context-usage" title={contextUsage.description} aria-label={`上下文用量估算 ${contextUsage.label} tokens，${contextUsage.percent}%`}>
          <span>上下文 <strong>{contextUsage.percent}%</strong></span>
          <meter min={0} max={100} value={contextUsage.percent} aria-label="上下文占用比例" />
        </div>}
        <span className="composer-hint">{running ? (stopping ? '正在停止当前任务…' : onStop ? '任务处理中，可随时停止或切换到其他会话' : '任务处理中，可以先切换到其他会话') : 'Enter 发送 · Shift+Enter 换行'}</span>
      </div>}
    </form>
  )
}
