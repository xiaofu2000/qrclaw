/**
 * 消息附件的本地预览地址缓存。<img src> 带不了工作空间请求头，所以先用接口取成 Blob 再生成地址；
 * 同一附件只取一次，刚发送的图片直接复用输入框里的预览地址。
 */
import { objectUrl } from '../composer/attachments'

export type AttachmentLoader = (sessionId: string, fileId: string) => Promise<Blob>

const previews = new Map<string, Promise<string>>()
const key = (sessionId: string, fileId: string) => `${sessionId}/${fileId}`

/** 发送时登记输入框的预览地址，聊天气泡不用再下载一次。 */
export function rememberPreview(sessionId: string, fileId: string, url: string) {
  previews.set(key(sessionId, fileId), Promise.resolve(url))
}

/** 取图片附件的本地地址；读取失败时移出缓存，下次可以重试。 */
export function loadPreview(sessionId: string, fileId: string, load: AttachmentLoader): Promise<string> {
  const id = key(sessionId, fileId)
  let pending = previews.get(id)
  if (!pending) {
    pending = load(sessionId, fileId).then(blob => {
      const url = objectUrl(blob)
      if (!url) throw new Error('无法生成预览')
      return url
    })
    pending.catch(() => previews.delete(id))
    previews.set(id, pending)
  }
  return pending
}
