/** 图片请求需要工作空间请求头，先取 Blob 再生成浏览器预览地址。 */
import { objectUrl, revokeObjectUrl } from '../composer/attachments'

export type AttachmentLoader = (sessionId: string, fileId: string) => Promise<Blob>

type Preview = { url: Promise<string>; users: number }

/** 同一工作空间内的缩略图和大图共享请求，最后一个使用者离开时回收地址。 */
export function createPreviewCache(load: AttachmentLoader) {
  const previews = new Map<string, Preview>()

  /** 每次获取对应一次释放。旧请求失败或结束时不能删除重试生成的新预览。 */
  return function acquire(sessionId: string, fileId: string) {
    const id = `${sessionId}/${fileId}`
    let preview = previews.get(id)
    if (!preview) {
      const url = load(sessionId, fileId).then(blob => {
        const value = objectUrl(blob)
        if (!value) throw new Error('无法生成预览')
        return value
      })
      preview = { url, users: 0 }
      previews.set(id, preview)
      url.catch(() => { if (previews.get(id) === preview) previews.delete(id) })
    }
    preview.users++
    const current = preview
    /** 下载未完成就切走时，等地址生成后立即回收。 */
    function release() {
      if (--current.users > 0) return
      if (previews.get(id) === current) previews.delete(id)
      void current.url.then(revokeObjectUrl, () => {})
    }
    return { url: current.url, release }
  }
}
