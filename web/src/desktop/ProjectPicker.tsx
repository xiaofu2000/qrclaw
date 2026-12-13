import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, Check, ChevronRight, Folder, Pencil, Plus, Trash2, X } from 'lucide-react'
import type { Conversation } from '../lib/types'
import { useProjects } from './useProjects'
import { confirmAction } from './confirmAction'
import './dialogs.css'

type Props = {
  workspaceId: string
  conversations: Conversation[]
  activeId: string
  onOpen: (id: string) => void
  onClose: () => void
}

/** 工作空间变化时完全重新载入对应的本地分组。 */
export function ProjectPicker(props: Props) {
  return <ProjectDialog key={props.workspaceId} {...props} />
}

/** 在项目中打开对话，或按标题查找并勾选已有对话。 */
function ProjectDialog({ workspaceId, conversations, activeId, onOpen, onClose }: Props) {
  const ref = useRef<HTMLDialogElement>(null)
  const model = useProjects(workspaceId, conversations)
  const [name, setName] = useState('')
  const [mode, setMode] = useState<'view' | 'name' | 'members'>('view')
  const adding = mode === 'members'
  const rows = model.visible.filter(item => adding || model.members.has(item.id))

  useEffect(() => {
    const dialog = ref.current!
    dialog.showModal()
    return () => dialog.close()
  }, [])

  /** 从编辑状态返回项目页，再从项目页回到目录。 */
  function back() {
    if (mode !== 'view') {
      setMode('view')
      model.open(model.selected)
    } else model.open('')
  }

  /** 新建和改名使用同一个表单。 */
  function editName() {
    setName(model.selected)
    setMode('name')
  }

  /** 删除只影响当前分组，确认后执行。 */
  async function removeProject() {
    if (await confirmAction('删除项目「' + model.selected + '」？其中的对话会保留。')) model.remove()
  }

  const heading = mode === 'name' ? (model.selected ? '重命名项目' : '新建项目') : model.selected || '项目'
  return <dialog ref={ref} className="qr-projects" aria-label="项目" onCancel={onClose}
    onKeyDown={event => event.stopPropagation()} onClick={event => {
      if (event.target === event.currentTarget) onClose()
    }}>
    <section>
      <header>
        {(model.selected || mode === 'name') && <button aria-label="返回项目" onClick={back}><ArrowLeft /></button>}
        <h2>{heading}</h2>
        {model.selected && mode === 'view' && <>
          <button aria-label="重命名项目" onClick={editName}><Pencil /></button>
          <button aria-label="删除项目" onClick={removeProject}><Trash2 /></button>
        </>}
        <button aria-label="关闭项目" onClick={onClose}><X /></button>
      </header>
      {model.error && <p role="alert">{model.error}</p>}
      {mode === 'name' ? <form onSubmit={event => {
        event.preventDefault()
        if (model.saveName(name)) setMode(model.selected ? 'view' : 'members')
      }}>
        <input autoFocus aria-label="项目名称" maxLength={48} placeholder="项目名称" value={name}
          onChange={event => setName(event.target.value)} />
        <button disabled={!name.trim()} type="submit">保存</button>
      </form> : !model.selected ? <>
        {model.projects && <button className="project-row primary" onClick={editName}><Plus />新建项目</button>}
        {!model.projects?.length && !model.error && <p>把相关对话放到同一个项目里，方便下次继续。</p>}
        {model.projects?.map(p => <button key={p.name} className="project-row" onClick={() => model.open(p.name)}>
          <Folder /><span>{p.name}</span><small>{p.count} 条对话</small><ChevronRight />
        </button>)}
      </> : <>
        {adding ? <div className="project-search">
          <input autoFocus aria-label="查找对话" placeholder="查找对话" value={model.query}
            onChange={event => model.setQuery(event.target.value)} />
          <button onClick={back}>完成</button>
        </div> : <button className="project-row primary" onClick={() => setMode('members')}><Plus />管理对话</button>}
        {!rows.length && <p>{adding ? '没有可添加的对话。' : '还没有对话，点击「管理对话」即可添加。'}</p>}
        {rows.map(c => <button key={c.id} className="project-row"
          aria-pressed={adding ? model.members.has(c.id) : undefined}
          onClick={() => {
            if (adding) model.toggle(c.id)
            else { onClose(); onOpen(c.id) }
          }}>
          {adding && (model.members.has(c.id) ? <Check /> : <Plus />)}
          <span>{c.title}</span>{c.id === activeId && <small>当前对话</small>}{!adding && <ChevronRight />}
        </button>)}
      </>}
    </section>
  </dialog>
}
