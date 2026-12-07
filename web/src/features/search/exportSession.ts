import { createSearchApi, type ExportFormat, type SearchApiClient } from './searchApi'

/** 把 Blob 存成文件：生成临时 objectURL，用隐藏的 <a download> 触发下载后立即释放。 */
export function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.style.display = 'none'
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 0)
}

/** 导出一个会话并下载；失败时弹窗说明原因。 */
export async function exportConversation(api: SearchApiClient, sessionId: string, format: ExportFormat) {
  try {
    const { blob, filename } = await createSearchApi(api).exportSession(sessionId, format)
    saveBlob(blob, filename)
  } catch (failure) {
    window.alert(`导出失败：${(failure as { message?: string } | null)?.message || String(failure)}`)
  }
}
