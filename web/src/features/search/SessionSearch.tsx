import type { ReactNode } from 'react'
import { LoaderCircle, Search, X } from 'lucide-react'
import type { SearchApiClient } from './searchApi'
import { useSessionSearch } from './useSessionSearch'
import { splitHighlight } from './highlight'
import './search.css'

/** 把片段里的关键词用 <mark> 标出来。 */
function highlighted(text: string, terms: string[]) {
  return splitHighlight(text, terms).map((part, index) => part.hit ? <mark key={index}>{part.text}</mark> : <span key={index}>{part.text}</span>)
}

type SessionSearchProps = {
  api?: SearchApiClient
  workspaceId?: string
  activeId: string
  onSelect: (conversationId: string) => void
  /** 没有关键词时显示的普通会话列表 */
  children: ReactNode
}

/** 侧栏会话区：上方搜索框；有关键词时显示搜索结果，清空后恢复普通列表。没有 api 时只显示列表。 */
export function SessionSearch({ api, workspaceId = '', activeId, onSelect, children }: SessionSearchProps) {
  const search = useSessionSearch(api, workspaceId)
  if (!search.available) return <>{children}</>
  return (
    <div className="session-search">
      <div className="session-search-box" role="search">
        <Search size={15} aria-hidden="true" />
        <input type="search" aria-label="搜索历史会话" placeholder="搜索历史会话（多个词用空格分开）" value={search.query}
          onChange={event => search.setQuery(event.target.value)}
          onKeyDown={event => { if (event.key === 'Escape') search.clear() }} />
        {search.loading && <LoaderCircle size={15} className="spin" aria-label="正在搜索" />}
        {search.query && !search.loading && (
          <button type="button" className="session-search-clear" aria-label="清空搜索" onClick={search.clear}><X size={14} /></button>
        )}
      </div>
      {search.active ? (
        <div className="session-search-results" aria-live="polite">
          {search.error ? <p className="session-search-hint error" role="alert">{search.error}</p>
            : search.loading && !search.items.length ? <p className="session-search-hint">正在搜索…</p>
              : !search.items.length ? <p className="session-search-hint">没有找到包含「{search.query.trim()}」的会话</p>
                : <>
                  <p className="session-search-hint">找到 {search.total} 个会话{search.total > search.items.length ? `，显示最近的 ${search.items.length} 个` : ''}</p>
                  <ul className="session-search-list">
                    {search.items.map(item => (
                      <li key={item.id}>
                        <button type="button" className={`session-search-item ${item.id === activeId ? 'active' : ''}`}
                          aria-current={item.id === activeId ? 'page' : undefined} onClick={() => onSelect(item.id)}>
                          <span className="session-search-title">{highlighted(item.title, search.terms)}</span>
                          {item.matches.map(match => (
                            <span key={match.message_index} className="session-search-snippet">
                              <b>{match.role === 'user' ? '你' : '助手'}：</b>{highlighted(match.snippet, search.terms)}
                            </span>
                          ))}
                          <span className="session-search-meta">{item.updated_at}{item.match_count > item.matches.length ? ` · 共 ${item.match_count} 处` : ''}</span>
                        </button>
                      </li>
                    ))}
                  </ul>
                </>}
        </div>
      ) : children}
    </div>
  )
}
