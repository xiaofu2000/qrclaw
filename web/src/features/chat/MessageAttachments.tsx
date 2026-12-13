import { useEffect, useMemo, useState } from 'react'
import { FileText, ImageOff, LoaderCircle, X } from 'lucide-react'
import type { Attachment } from '../../lib/types'
import { formatFileSize } from '../composer/attachments'
import { createPreviewCache, type AttachmentLoader } from './attachmentPreview'

type Props = { sessionId: string; attachments: Attachment[]; load?: AttachmentLoader }
type ImageProps = { sessionId: string; attachment: Attachment; acquire?: ReturnType<typeof createPreviewCache> }

/** 用户消息里的附件：图片显示缩略图，文本文件显示文件名卡片；点击都能打开查看。 */
export function MessageAttachments({ sessionId, attachments, load }: Props) {
  const [viewing, setViewing] = useState<Attachment | null>(null)
  const acquire = useMemo(() => load && createPreviewCache(load), [load])
  return <div className="message-attachments">
    {attachments.map(attachment => attachment.kind === 'image'
      ? <button key={attachment.id} type="button" className="attachment-thumb" title={attachment.name}
        aria-label={`查看图片 ${attachment.name}`} onClick={() => setViewing(attachment)}>
        <AttachmentImage sessionId={sessionId} attachment={attachment} acquire={acquire} />
      </button>
      : <button key={attachment.id} type="button" className="attachment-file" title={attachment.name}
        aria-label={`查看文件 ${attachment.name}`} onClick={() => setViewing(attachment)}>
        <FileText size={18} aria-hidden="true" />
        <span className="attachment-file-text"><strong>{attachment.name}</strong><span>{formatFileSize(attachment.size)}</span></span>
      </button>)}
    {viewing && <AttachmentViewer sessionId={sessionId} attachment={viewing} load={load} acquire={acquire} onClose={() => setViewing(null)} />}
  </div>
}

/** 按需读取图片；附件已删除或读取失败时显示占位。 */
function AttachmentImage({ sessionId, attachment, acquire, large = false }: ImageProps & { large?: boolean }) {
  const [state, setState] = useState<{ url?: string; failed?: boolean }>({})
  // 只按附件 ID 读取：消息重新整理后对象会变，但同一附件不必重新取图。
  const fileId = attachment.id
  useEffect(() => {
    if (!acquire) { setState({ failed: true }); return }
    setState({})
    let cancelled = false
    const preview = acquire(sessionId, fileId)
    preview.url
      .then(url => { if (!cancelled) setState({ url }) })
      .catch(() => { if (!cancelled) setState({ failed: true }) })
    return () => {
      cancelled = true
      preview.release()
    }
  }, [sessionId, fileId, acquire])
  if (state.url) return <img src={state.url} alt={attachment.name} className={large ? 'attachment-viewer-image' : undefined} />
  if (state.failed) return <span className="attachment-missing"><ImageOff size={18} aria-hidden="true" />{large ? '图片已删除或无法读取' : ''}</span>
  return <span className="attachment-missing"><LoaderCircle size={16} className="spin" aria-hidden="true" /></span>
}

/** 查看大图或文本内容；点遮罩、关闭按钮或按 Esc 关闭。 */
function AttachmentViewer({ sessionId, attachment, load, acquire, onClose }: ImageProps & { load?: AttachmentLoader; onClose: () => void }) {
  const [text, setText] = useState<{ value?: string; failed?: boolean }>({})
  useEffect(() => {
    function onKey(event: KeyboardEvent) { if (event.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  const { id: fileId, kind } = attachment
  useEffect(() => {
    if (kind !== 'text') return
    if (!load) { setText({ failed: true }); return }
    let cancelled = false
    load(sessionId, fileId).then(blob => blob.text())
      .then(value => { if (!cancelled) setText({ value: value.length > 200_000 ? `${value.slice(0, 200_000)}\n……（内容过长，只显示前 200000 个字符）` : value }) })
      .catch(() => { if (!cancelled) setText({ failed: true }) })
    return () => { cancelled = true }
  }, [sessionId, fileId, kind, load])
  return <div className="attachment-viewer" role="dialog" aria-modal="true" aria-label={`查看附件 ${attachment.name}`} onClick={onClose}>
    <div className="attachment-viewer-panel" onClick={event => event.stopPropagation()}>
      <div className="attachment-viewer-head">
        <strong title={attachment.name}>{attachment.name}</strong><span>{formatFileSize(attachment.size)}</span>
        <button type="button" autoFocus aria-label="关闭附件预览" onClick={onClose}><X size={16} /></button>
      </div>
      {attachment.kind === 'image'
        ? <AttachmentImage sessionId={sessionId} attachment={attachment} acquire={acquire} large />
        : text.failed ? <p className="attachment-viewer-empty">附件已删除或无法读取</p>
          : text.value === undefined ? <p className="attachment-viewer-empty">正在读取…</p>
            : <pre className="attachment-viewer-text">{text.value}</pre>}
    </div>
  </div>
}
