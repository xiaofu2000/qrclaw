import './dialogs.css'

/** 桌面端使用应用内的原生 dialog，让 WebView 也能可靠地确认或取消删除操作。 */
export async function confirmAction(message: string): Promise<boolean> {
  const host = document.getElementById('qrclaw-studio')
  if (!host) return window.confirm(message)

  const dialog = document.createElement('dialog')
  dialog.className = 'qr-confirm'
  dialog.setAttribute('aria-label', '确认删除')
  const prompt = document.createElement('p')
  prompt.textContent = message
  const actions = document.createElement('div')
  const cancel = document.createElement('button')
  const confirm = document.createElement('button')
  cancel.textContent = '取消'
  confirm.textContent = '删除'
  cancel.autofocus = true
  cancel.onclick = () => dialog.close()
  confirm.onclick = () => dialog.close('delete')
  actions.append(cancel, confirm)
  dialog.append(prompt, actions)
  host.append(dialog)
  dialog.onkeydown = event => event.stopPropagation()

  return new Promise(resolve => {
    dialog.onclose = () => {
      dialog.remove()
      resolve(dialog.returnValue === 'delete')
    }
    dialog.showModal()
  })
}
