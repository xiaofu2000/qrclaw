const { test } = require('node:test')
const assert = require('node:assert/strict')
const { resolveObjectURL } = require('node:buffer')
const { loadModule, hookRuntime, collectNodes, textOf, deferred } = require('./helpers/load.cjs')

const plain = value => JSON.parse(JSON.stringify(value))
const session = id => ({ id, title: id, history_version: 0, message_count: 0, updated_at: '', messages: [], events: [], total_tokens: 0, run_status: 'idle', run_error: null })
const file = (name, size, type = 'text/plain') => ({ name, size, type })
const ref = (id, name, kind = 'text') => ({ id, name, mime: kind === 'image' ? 'image/png' : 'text/plain', size: 5, kind })

/** 渲染真实输入框；附件相关的回调都记录下来。 */
function composer(overrides = {}, runtime = hookRuntime()) {
  const calls = { sent: [], added: [], removed: [], clicked: 0 }
  const element = { style: {}, scrollHeight: 20, click: () => calls.clicked++ }
  const { Composer } = loadModule('src/features/composer/Composer.tsx', { globals: { URL }, mocks: {
    react: { ...runtime.react, useRef: () => ({ current: element }), useLayoutEffect: () => {} } } })
  const tree = Composer({ value: '看看这个', onChange: () => {}, onSend: value => calls.sent.push(value),
    disabled: false, loading: false, running: false, planEnabled: false, onTogglePlan: () => {}, contextUsage: null, compressionNotice: null,
    attachments: [], onAddFiles: files => calls.added.push(files), onRemoveAttachment: id => calls.removed.push(id), ...overrides })
  const nodes = collectNodes(tree)
  return { calls, tree, nodes,
    input: nodes.find(node => node.type === 'textarea'),
    fileInput: nodes.find(node => node.type === 'input' && node.props.type === 'file'),
    attach: nodes.find(node => node.props?.['aria-label'] === '添加附件'),
    send: nodes.find(node => node.props?.type === 'submit') }
}

test('回形针按钮打开文件选择，选中的文件交给上层上传，并清空选择框以便重复选择同一文件', () => {
  const view = composer()
  view.attach.props.onClick()
  assert.equal(view.calls.clicked, 1)
  const target = { files: [file('a.txt', 3)], value: 'C:\\fakepath\\a.txt' }
  view.fileInput.props.onChange({ target })
  assert.deepEqual(plain(view.calls.added), [[{ name: 'a.txt', size: 3, type: 'text/plain' }]])
  assert.equal(target.value, '')
  assert.equal(composer({ loading: true }).attach.props.disabled, true)
  assert.equal(composer({ onAddFiles: undefined }).attach, undefined)
})

test('已选附件显示成卡片：图片缩略图、文件大小、上传中与失败原因，移除按钮按附件移除', () => {
  const runtime = hookRuntime()
  const attachments = [
    { localId: 'l1', name: '截图.png', size: 2048, mime: 'image/png', status: 'ready', ref: ref('f1', '截图.png', 'image'), previewFile: new Blob(['图片']) },
    { localId: 'l2', name: '日志.log', size: 3 * 1024 * 1024, mime: 'text/plain', status: 'uploading' },
    { localId: 'l3', name: '报告.pdf', size: 10, mime: 'application/pdf', status: 'error', error: '上传失败：暂不支持PDF 文件' },
  ]
  const view = composer({ attachments }, runtime)
  const chips = view.nodes.filter(node => node.type === 'li')
  assert.deepEqual(chips.map(node => node.props.className), ['attachment-chip ready', 'attachment-chip uploading', 'attachment-chip error'])
  const thumbnail = collectNodes(chips[0]).find(node => node.props.file === attachments[0].previewFile)
  const render = () => runtime.render(() => thumbnail.type(thumbnail.props))
  render()
  const image = render()
  assert.equal(image.type, 'img')
  assert.ok(resolveObjectURL(image.props.src))
  runtime.close()
  assert.equal(resolveObjectURL(image.props.src), undefined)
  assert.match(textOf(chips[0]), /截图\.png2 KB/)
  assert.match(textOf(chips[1]), /上传中/)
  assert.match(textOf(chips[2]), /暂不支持PDF/)
  collectNodes(chips[2]).find(node => node.props?.['aria-label'] === '移除附件 报告.pdf').props.onClick()
  assert.deepEqual(view.calls.removed, ['l3'])
})

test('附件上传中或失败时不能发送，并提示原因；全部上传完成后可以发送', () => {
  const uploading = composer({ attachments: [{ localId: 'l1', name: 'a.txt', size: 1, mime: '', status: 'uploading' }] })
  assert.equal(uploading.send.props.disabled, true)
  assert.match(textOf(uploading.tree), /上传中，完成后才能发送/)
  uploading.input.props.onKeyDown({ key: 'Enter', shiftKey: false, nativeEvent: {}, preventDefault() {} })
  uploading.tree.props.onSubmit({ preventDefault() {} })
  assert.deepEqual(uploading.calls.sent, [])
  const failed = composer({ attachments: [{ localId: 'l1', name: 'a.pdf', size: 1, mime: '', status: 'error', error: '不支持' }] })
  assert.equal(failed.send.props.disabled, true)
  assert.match(textOf(failed.tree), /请移除后再发送/)
  const noText = composer({ value: ' ', attachments: [{ localId: 'l1', name: 'a.txt', size: 1, mime: '', status: 'ready', ref: ref('f1', 'a.txt') }] })
  assert.match(textOf(noText.tree), /文字说明/)
  const ready = composer({ attachments: [{ localId: 'l1', name: 'a.txt', size: 1, mime: '', status: 'ready', ref: ref('f1', 'a.txt') }] })
  assert.equal(ready.send.props.disabled, false)
  ready.tree.props.onSubmit({ preventDefault() {} })
  assert.deepEqual(ready.calls.sent, ['看看这个'])
})

test('粘贴截图和拖入文件作为附件；剪贴板里有文字时照常粘贴文字', () => {
  const view = composer()
  let prevented = 0
  const image = file('image.png', 100, 'image/png')
  view.input.props.onPaste({ clipboardData: { files: [image], getData: () => '' }, preventDefault: () => prevented++ })
  view.input.props.onPaste({ clipboardData: { files: [image], getData: () => '表格文字' }, preventDefault: () => prevented++ })
  view.input.props.onPaste({ clipboardData: { files: [], getData: () => '文字' }, preventDefault: () => prevented++ })
  assert.equal(prevented, 1)
  assert.equal(view.calls.added.length, 1)
  const classes = new Set()
  const currentTarget = { classList: { add: name => classes.add(name), remove: name => classes.delete(name) }, contains: () => false }
  view.tree.props.onDragOver({ dataTransfer: { types: ['Files'] }, currentTarget, preventDefault: () => prevented++ })
  assert.ok(classes.has('dragging'))
  view.tree.props.onDrop({ dataTransfer: { files: [file('a.md', 2)] }, currentTarget, preventDefault: () => prevented++ })
  assert.ok(!classes.has('dragging'))
  assert.equal(view.calls.added.length, 2)
  assert.equal(view.calls.added[1][0].name, 'a.md')
  // 拖动选中的文字不拦截。
  view.tree.props.onDragOver({ dataTransfer: { types: ['text/plain'] }, currentTarget, preventDefault: () => prevented++ })
  assert.equal(prevented, 3)
})

/** 驱动真实的 useChatWorkspace，接口用替身。 */
function workspace(api) {
  const runtime = hookRuntime()
  const { useChatWorkspace } = loadModule('src/features/chat/useChatWorkspace.ts', {
    mocks: { react: runtime.react },
    globals: { setTimeout: () => 0, clearTimeout: () => {}, AbortController, localStorage: { getItem: () => null, setItem: () => {} } },
  })
  const render = () => runtime.render(() => useChatWorkspace(api))
  render()
  return {
    render,
    async flush() {
      for (let i = 0; i < 3; i++) { await new Promise(resolve => setImmediate(resolve)); render() }
      return render()
    },
    close: runtime.close,
  }
}

function client() {
  const sessions = { A: session('A'), B: session('B') }
  const api = {
    sessions, uploads: [], deleted: [], chats: [],
    health: async () => ({}),
    listSessions: async () => Object.values(sessions),
    getSession: async id => sessions[id],
    createSession: async () => sessions.B,
    chatStream: async (id, content, _delta, onReady, editId, plan, attachmentIds) => {
      api.chats.push({ id, content, editId, attachmentIds })
      onReady?.()
    },
    streamEvents: async () => {},
    uploadAttachment: (id, upload) => {
      const pending = deferred()
      api.uploads.push({ id, upload, pending })
      return pending.promise
    },
    deleteAttachment: async (id, fileId) => { api.deleted.push([id, fileId]) },
  }
  return api
}

test('选择附件后上传，完成后随消息发送 attachmentIds，乐观插入的消息也带上附件', async () => {
  const api = client()
  api.fetchAttachment = async () => '服务端图片'
  const hook = workspace(api)
  let view = await hook.flush()
  const photo = file('图.png', 8, 'image/png')
  view.addAttachments([file('需求.md', 5), photo])
  view = hook.render()
  assert.deepEqual(plain(view.attachments.map(item => item.status)), ['uploading', 'uploading'])
  assert.deepEqual(api.uploads.map(item => [item.id, item.upload.name]), [['A', '需求.md'], ['A', '图.png']])
  await view.send('请看附件')
  assert.equal(api.chats.length, 0, '上传完成前不能发送')
  api.uploads[0].pending.resolve(ref('f1', '需求.md'))
  api.uploads[1].pending.resolve(ref('f2', '图.png', 'image'))
  view = await hook.flush()
  assert.deepEqual(plain(view.attachments.map(item => item.status)), ['ready', 'ready'])
  const gate = deferred()
  const original = api.chatStream
  api.chatStream = async (...args) => { await original(...args); return gate.promise }
  const sending = view.send('请看附件')
  view = hook.render()
  assert.deepEqual(plain(api.chats[0].attachmentIds), ['f1', 'f2'])
  assert.deepEqual(plain(view.attachments), [], '发送后清空输入框的附件')
  const optimistic = view.messages.at(-1)
  assert.equal(optimistic.content, '请看附件')
  assert.deepEqual(plain(optimistic.attachments.map(item => item.id)), ['f1', 'f2'])
  assert.equal(await view.loadAttachment('A', 'f2'), photo)
  assert.equal(await view.loadAttachment('B', 'f2'), '服务端图片')
  gate.resolve()
  await sending
  assert.equal(await view.loadAttachment('A', 'f2'), '服务端图片')
  api.chatStream = original
  // 不带附件的消息不传 attachmentIds。
  view = await hook.flush()
  await view.send('普通消息')
  assert.equal(api.chats[1].attachmentIds, undefined)
  hook.close()
})

test('上传失败显示服务端的中文原因；超限文件不发请求；移除已上传的附件同时删除服务端文件', async () => {
  const api = client()
  const hook = workspace(api)
  let view = await hook.flush()
  view.addAttachments([file('报告.pdf', 10, 'application/pdf'), file('大.txt', 11 * 1024 * 1024), file('ok.txt', 3)])
  view = hook.render()
  assert.equal(api.uploads.length, 2)
  assert.match(view.attachments[1].error, /超过 10 MB/)
  api.uploads[0].pending.reject(new Error('暂不支持PDF 文件。目前只支持图片和文本'))
  api.uploads[1].pending.resolve(ref('f9', 'ok.txt'))
  view = await hook.flush()
  assert.equal(view.attachments[0].status, 'error')
  assert.match(view.attachments[0].error, /^上传失败：暂不支持PDF/)
  await view.send('发不出去')
  assert.equal(api.chats.length, 0)
  view.removeAttachment(view.attachments[2].localId)
  view = hook.render()
  assert.deepEqual(api.deleted, [['A', 'f9']])
  assert.equal(view.attachments.length, 2)
  hook.close()
})

test('附件按会话保留；上传途中移除的附件完成后被删除，不回到输入框', async () => {
  const api = client()
  const hook = workspace(api)
  let view = await hook.flush()
  view.addAttachments([file('a.txt', 1), file('b.txt', 1)])
  view = hook.render()
  view.removeAttachment(view.attachments[0].localId)
  view = hook.render()
  await view.loadConversation('B')
  view = await hook.flush()
  assert.deepEqual(plain(view.attachments), [])
  api.uploads[0].pending.resolve(ref('fa', 'a.txt'))
  api.uploads[1].pending.resolve(ref('fb', 'b.txt'))
  view = await hook.flush()
  assert.deepEqual(api.deleted, [['A', 'fa']])
  await view.loadConversation('A')
  view = await hook.flush()
  assert.deepEqual(plain(view.attachments.map(item => [item.name, item.status])), [['b.txt', 'ready']])
  hook.close()
})

test('请求未被接收时恢复附件，可以直接重发', async () => {
  const api = client()
  api.chatStream = async () => { throw new Error('网络断开') }
  const hook = workspace(api)
  let view = await hook.flush()
  const photo = file('a.png', 1, 'image/png')
  view.addAttachments([photo])
  api.uploads[0].pending.resolve(ref('fa', 'a.png', 'image'))
  view = await hook.flush()
  await view.send('第一次')
  view = await hook.flush()
  assert.deepEqual(plain(view.attachments.map(item => item.ref.id)), ['fa'])
  assert.equal(view.attachments[0].previewFile, photo)
  assert.equal(view.draft, '第一次')
  hook.close()
})

test('上传与下载请求带工作空间头，请求体是文件原始字节；聊天请求只在有附件时带 attachment_ids', async () => {
  const requests = []
  const responses = []
  const { createApiClient } = loadModule('src/lib/api.ts', {
    transform: source => source.replace(/^const baseUrl = .*$/m, "const baseUrl = ''"),
    globals: { TextDecoder, fetch: async (url, options) => { requests.push({ url, options }); return responses.shift() } },
  })
  const api = createApiClient()
  api.setWorkspace('work')
  const blob = new Blob(['hello'], { type: 'text/markdown' })
  blob.name = '笔 记.md'
  responses.push({ ok: true, json: async () => ref('f1', '笔 记.md') })
  assert.equal((await api.uploadAttachment('S 1', blob)).id, 'f1')
  assert.equal(requests[0].url, '/v1/sessions/S%201/files?name=%E7%AC%94%20%E8%AE%B0.md')
  assert.equal(requests[0].options.method, 'POST')
  assert.equal(requests[0].options.body, blob)
  assert.equal(requests[0].options.headers['Content-Type'], 'text/markdown')
  assert.equal(requests[0].options.headers['X-QRClaw-Workspace'], 'work')
  responses.push({ ok: false, status: 400, json: async () => ({ detail: '暂不支持PDF 文件' }) })
  await assert.rejects(api.uploadAttachment('S', blob), error => error.message === '暂不支持PDF 文件' && error.status === 400)
  responses.push({ ok: true, blob: async () => 'BLOB' })
  assert.equal(await api.fetchAttachment('S', 'f1'), 'BLOB')
  assert.equal(requests[2].url, '/v1/sessions/S/files/f1')
  assert.equal(requests[2].options.headers['X-QRClaw-Workspace'], 'work')

  const done = { ok: true, body: { getReader: () => {
    const chunks = [new TextEncoder().encode('data: [DONE]\n\n')]
    return { read: async () => chunks.length ? { done: false, value: chunks.shift() } : { done: true }, releaseLock() {}, cancel: async () => {} }
  } } }
  responses.push(done, { ...done })
  await api.chatStream('S', '看图', () => {}, undefined, undefined, false, ['f1', 'f2'])
  await api.chatStream('S', '普通', () => {})
  assert.deepEqual(JSON.parse(requests[3].options.body).attachment_ids, ['f1', 'f2'])
  assert.equal('attachment_ids' in JSON.parse(requests[4].options.body), false)
})

test('消息里的附件规范化：只保留用户消息中有 ID 的附件，缺省字段补默认值', () => {
  const { normalizeAttachments, normalizeMessages } = loadModule('src/features/chat/chatModel.ts')
  assert.equal(normalizeAttachments(undefined), undefined)
  assert.equal(normalizeAttachments([]), undefined)
  assert.deepEqual(plain(normalizeAttachments([null, { name: '无 ID' }, { id: 'f1', kind: 'image', size: -1 }, { id: 'f2', name: 'a.txt', mime: 'text/plain', size: 3, kind: 'weird' }])), [
    { id: 'f1', name: '未命名文件', mime: '', size: 0, kind: 'image' },
    { id: 'f2', name: 'a.txt', mime: 'text/plain', size: 3, kind: 'text' },
  ])
  const [user, reply] = normalizeMessages('A', [
    { role: 'user', content: '看图', attachments: [ref('f1', '图.png', 'image')] },
    { role: 'assistant', content: '好的', attachments: [ref('f2', 'x')] },
  ])
  assert.deepEqual(plain(user.attachments), [ref('f1', '图.png', 'image')])
  assert.equal('attachments' in reply, false)
  assert.equal('attachments' in normalizeMessages('A', [{ role: 'user', content: '没有附件' }])[0], false)
})

test('聊天气泡显示用户消息的附件，并把读取函数传下去', () => {
  const { ChatPanel } = loadModule('src/features/chat/ChatPanel.tsx', { mocks: {
    react: { useRef: initial => ({ current: initial }), useState: initial => [initial, () => {}], useLayoutEffect: () => {}, useEffect: () => {} },
    'react-markdown': { default: 'Markdown' }, 'remark-gfm': { default: {} },
  } })
  const load = async () => 'blob'
  const attachments = [ref('f1', '图.png', 'image'), ref('f2', '说明.txt')]
  const tree = ChatPanel({ sessionId: 'A', timeline: [{ id: 'm0', uuid: 'u1', role: 'user', content: '看看', attachments }, { id: 'm1', role: 'user', content: '没有附件' }],
    streaming: '', running: false, queued: false, loading: false, mutating: false, visible: true, unreadReplyId: null, onReplyRead: () => {},
    onSelectSubAgent: () => {}, onEditLatestMessage: () => {}, onDeleteLatestMessage: () => {}, loadAttachment: load })
  const lists = collectNodes(tree).filter(node => node.props?.attachments)
  assert.equal(lists.length, 1)
  assert.equal(lists[0].props.sessionId, 'A')
  assert.equal(lists[0].props.load, load)
  assert.equal(lists[0].props.attachments, attachments)

  const { MessageAttachments } = loadModule('src/features/chat/MessageAttachments.tsx', { mocks: { react: hookRuntime().react } })
  const nodes = collectNodes(MessageAttachments({ sessionId: 'A', attachments, load }))
  assert.ok(nodes.some(node => node.props?.['aria-label'] === '查看图片 图.png'))
  const fileCard = nodes.find(node => node.props?.['aria-label'] === '查看文件 说明.txt')
  assert.match(textOf(fileCard), /说明\.txt5 B/)
})

test('缩略图和大图共用一次下载，关闭最后一处预览后地址失效，重新打开重新读取', async () => {
  const { createPreviewCache } = loadModule('src/features/chat/attachmentPreview.ts', { globals: { URL } })
  let reads = 0
  const acquire = createPreviewCache(async () => new Blob([String(++reads)]))
  const small = acquire('A', 'f1')
  const large = acquire('A', 'f1')
  const url = await small.url
  assert.equal(await large.url, url)
  assert.equal(reads, 1)
  large.release()
  await Promise.resolve()
  assert.ok(resolveObjectURL(url))
  small.release()
  await Promise.resolve()
  assert.equal(resolveObjectURL(url), undefined)

  const reopened = acquire('A', 'f1')
  assert.notEqual(await reopened.url, url)
  assert.equal(reads, 2)
  reopened.release()
})

test('图片加载失败可重试，旧预览的清理不会删掉新的地址', async () => {
  const { createPreviewCache } = loadModule('src/features/chat/attachmentPreview.ts', { globals: { URL } })
  let calls = 0
  const acquire = createPreviewCache(async () => {
    if (++calls === 1) throw Error('读取失败')
    return new Blob(['图片'])
  })
  const old = acquire('A', 'f1')
  await assert.rejects(old.url, /读取失败/)
  const retry = acquire('A', 'f1')
  old.release()
  const viewer = acquire('A', 'f1')
  assert.equal(await retry.url, await viewer.url)
  assert.equal(calls, 2)
  retry.release()
  viewer.release()
})

test('图片下载完成前或完成后卸载聊天气泡，预览地址均不残留', async () => {
  for (const leaveEarly of [false, true]) {
    const runtime = hookRuntime()
    const urls = []
    const { MessageAttachments } = loadModule('src/features/chat/MessageAttachments.tsx', {
      mocks: { react: runtime.react },
      globals: { URL: {
        createObjectURL(blob) {
          const url = URL.createObjectURL(blob)
          urls.push(url)
          return url
        },
        revokeObjectURL: url => URL.revokeObjectURL(url),
      } },
    })
    const pending = deferred()
    const load = () => pending.promise
    const attachments = [ref('f1', '图片.png', 'image')]
    const render = () => runtime.render(() => {
      const tree = MessageAttachments({ sessionId: 'A', attachments, load })
      const thumbnail = collectNodes(tree).find(node => node.props.attachment === attachments[0])
      return thumbnail.type(thumbnail.props)
    })
    render()
    if (leaveEarly) runtime.close()
    pending.resolve(new Blob(['图片']))
    await new Promise(resolve => setImmediate(resolve))
    if (!leaveEarly) {
      assert.equal(render().type, 'img')
      assert.ok(resolveObjectURL(urls[0]))
      runtime.close()
      await Promise.resolve()
    }
    for (const url of urls) assert.equal(resolveObjectURL(url), undefined)
  }
})

test('附件大小显示与上传前检查', () => {
  const { formatFileSize, precheckFile, attachmentBlocker, MAX_ATTACHMENTS } = loadModule('src/features/composer/attachments.ts')
  assert.equal(formatFileSize(512), '512 B')
  assert.equal(formatFileSize(1536), '2 KB')
  assert.equal(formatFileSize(1024 * 1024), '1 MB')
  assert.equal(formatFileSize(2.5 * 1024 * 1024), '2.5 MB')
  assert.equal(precheckFile({ size: 10 }, 0), null)
  assert.match(precheckFile({ size: 10 }, MAX_ATTACHMENTS), /最多带 8 个/)
  assert.match(precheckFile({ size: 0 }, 0), /空的/)
  assert.equal(attachmentBlocker([], false), '')
})
