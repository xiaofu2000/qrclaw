/**
 * 输入框附件的纯数据规则：上传前的检查、发送前的阻拦原因、大小显示。
 * 上传和状态由 useChatWorkspace 按会话维护，这里不含 React 状态，便于测试。
 */
import type { Attachment } from '../../lib/types'

/** 与服务端 qrclaw/attachments.py 的限制保持一致；服务端仍会再校验一次。 */
export const MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
export const MAX_ATTACHMENTS = 8

/** 输入框里的一个附件：上传中、已上传（带服务端引用）或失败（带原因）。 */
export type DraftAttachment = {
  localId: string
  name: string
  size: number
  mime: string
  status: 'uploading' | 'ready' | 'error'
  error?: string
  ref?: Attachment
  /** 保留原图供草稿和刚发送的消息预览，浏览器地址由各自的视图管理。 */
  previewFile?: Blob
}

/** 1.2 MB、340 KB 这样的简短大小。 */
export function formatFileSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return ''
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`
  return `${(bytes / 1024 / 1024).toFixed(1).replace(/\.0$/, '')} MB`
}

/** 上传前就能判断的问题；类型由服务端按文件内容判断，原因会显示在卡片上。 */
export function precheckFile(file: { size: number }, acceptedCount: number): string | null {
  if (acceptedCount >= MAX_ATTACHMENTS) return `一条消息最多带 ${MAX_ATTACHMENTS} 个附件`
  if (file.size > MAX_ATTACHMENT_BYTES) return `文件超过 ${MAX_ATTACHMENT_BYTES / 1024 / 1024} MB 上限`
  if (file.size === 0) return '文件是空的，请选择有内容的文件'
  return null
}

/** 当前附件为什么还不能发送；可以发送时返回空字符串。 */
export function attachmentBlocker(items: DraftAttachment[], hasText: boolean): string {
  if (!items.length) return ''
  if (items.some(item => item.status === 'uploading')) return '附件上传中，完成后才能发送'
  if (items.some(item => item.status === 'error')) return '有附件上传失败，请移除后再发送'
  if (!hasText) return '请输入一句文字说明后再发送附件'
  return ''
}

/** 生成本地预览地址；运行环境不支持时返回 undefined（只是没有缩略图）。 */
export function objectUrl(blob: Blob): string | undefined {
  try { return typeof URL !== 'undefined' && URL.createObjectURL ? URL.createObjectURL(blob) : undefined }
  catch { return undefined }
}

export function revokeObjectUrl(url?: string) {
  if (!url) return
  try { URL.revokeObjectURL(url) } catch { /* 地址已失效时忽略。 */ }
}
