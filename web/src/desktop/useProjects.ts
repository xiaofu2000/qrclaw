import { useState } from 'react'
import type { Conversation } from '../lib/types'

type Project = { name: string; sessions: string[] }

/** 本地只保留项目名和会话 ID。会话正文和删除权限仍由共享服务管理。 */
function readProjects(key: string): Project[] {
  const data: unknown = JSON.parse(localStorage.getItem(key) ?? '[]')
  if (!Array.isArray(data) || data.some(p => typeof p?.name !== 'string' || !Array.isArray(p.sessions)
      || p.sessions.some((id: unknown) => typeof id !== 'string'))) {
    throw new Error('项目列表数据格式不正确')
  }
  return data
}

/** 项目 ViewModel。用名称标识分组，同一条对话可以加入多个分组。 */
export function useProjects(workspace: string, conversations: Conversation[]) {
  const key = 'qrclaw.desktop.projects.' + workspace
  const [projects, setProjects] = useState<Project[] | null>(() => {
    try { return readProjects(key) } catch { return null }
  })
  const [error, setError] = useState('')
  const [selected, setSelected] = useState('')
  const [query, setQuery] = useState('')
  const active = projects?.find(p => p.name === selected)
  const present = new Set(conversations.map(c => c.id))
  const members = new Set(active?.sessions)
  const visible = conversations.filter(c => c.title.toLowerCase().includes(query.trim().toLowerCase()))

  /** 写入成功再更新界面，存储满或不可用时保留原分组。 */
  function save(next: Project[]) {
    if (!projects) return false
    try {
      localStorage.setItem(key, JSON.stringify(next))
      setError('')
      setProjects(next)
      return true
    } catch {
      setError('项目保存失败，请检查本地存储空间。')
      return false
    }
  }

  /** 切换分组时清空上一个分组的检索条件。 */
  function open(name: string) {
    setSelected(name)
    setQuery('')
    setError('')
  }

  /** 新建项目，或重命名正在浏览的项目。 */
  function saveName(value: string) {
    const name = value.trim()
    if (!projects || !name) return false
    if (projects.some(p => p !== active && p.name === name)) {
      setError('这个项目名已被使用。')
      return false
    }
    const next = active
      ? projects.map(p => p === active ? { ...p, name } : p)
      : [...projects, { name, sessions: [] }]
    if (!save(next)) return false
    open(name)
    return true
  }

  /** 只切换一条引用，保留尚未加载的历史会话 ID。 */
  function toggle(id: string) {
    if (!active || !projects || !present.has(id)) return
    const sessions = members.has(id) ? active.sessions.filter(key => key !== id) : [...active.sessions, id]
    save(projects.map(p => p === active ? { ...p, sessions } : p))
  }

  /** 移除项目不会删除会话。 */
  function remove() {
    if (active && projects && save(projects.filter(p => p !== active))) open('')
  }

  return {
    projects: projects?.map(p => ({ name: p.name, count: p.sessions.filter(id => present.has(id)).length })),
    error: projects ? error : '无法读取本地项目。已保留原始数据，请检查存储后重新打开。',
    selected, open, saveName, toggle, remove, query, setQuery, members, visible,
  }
}
