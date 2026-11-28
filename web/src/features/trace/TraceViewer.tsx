import { useEffect, useMemo, useRef, useState } from 'react'
import { Activity, ChevronLeft, ChevronRight, Info, TriangleAlert, Wrench, X } from 'lucide-react'
import type { ApiClient } from '../../lib/api'
import { createTraceApi } from './traceApi'
import { CODE_HINTS, describeDiff, formatDuration, formatNumber, formatTime, messageText, prettyArguments, roleLabel } from './traceModel'
import type { MessageChange, TraceMessage } from './types'
import { useTraces, type TraceViewModel } from './useTraces'
import './trace.css'

type TracePanelProps = {
  api?: Pick<ApiClient, 'request'>
  sessionId: string | null
  /** 变化时重新读取列表，例如会话事件数。 */
  refreshKey: unknown
  /** 任务运行中定时刷新。 */
  running: boolean
  /** 轮次 ID（用户消息 uuid）到用户原话的映射，用作每轮的标题。 */
  turnTitles?: Record<string, string>
}

/** 属性栏里的「运行轨迹」区块：列出本会话每次模型调用，点开看完整提示词和返回。 */
export function TracePanel({ api, sessionId, refreshKey, running, turnTitles = {} }: TracePanelProps) {
  const traceApi = useMemo(() => api ? createTraceApi(api) : null, [api])
  const model = useTraces(traceApi, sessionId, refreshKey, running)
  return <>
    <TraceList model={model} running={running} turnTitles={turnTitles} available={Boolean(traceApi && sessionId)} />
    {model.selected && <TraceDialog model={model} />}
  </>
}

const FINISH_LABELS: Record<string, string> = { stop: '回答结束', tool_calls: '要调用工具', length: '输出被截断' }

/** 调用列表，按一轮对话分组，每轮显示调用次数和 token 合计。 */
export function TraceList({ model, running, turnTitles, available = true }: {
  model: TraceViewModel; running: boolean; turnTitles: Record<string, string>; available?: boolean
}) {
  const { turns, totals, items } = model
  return (
    <section className="inspector-section trace-section" aria-label="运行轨迹">
      <div className="trace-heading">
        <span className="panel-title"><Activity size={14} aria-hidden="true" />运行轨迹</span>
        {items.length > 0 && <span className="trace-total">共 {totals.calls} 次 · {formatNumber(totals.total)} tokens</span>}
      </div>
      <p className="trace-hint">每次调用模型记一条：发了什么、模型回了什么、用了多少 token。点开一条能看到完整提示词。</p>
      {model.error && <div className="trace-error">{model.error}</div>}
      {!available ? <div className="panel-value muted">会话载入后显示</div>
        : model.loading && !items.length ? <div className="panel-value muted">正在读取…</div>
        : !items.length ? <div className="panel-value muted">{running ? '等待第一次模型调用…' : '还没有模型调用记录'}</div>
        : <div className="trace-turns">
          {turns.map((turn, position) => {
            const title = turn.turnId ? turnTitles[turn.turnId] : ''
            return (
              <details key={`${turn.number}-${turn.turnId}`} className="trace-turn" open={position === turns.length - 1}>
                <summary>
                  <span className="trace-turn-title">第 {turn.number} 轮{title ? `：${title}` : ''}</span>
                  <span className="trace-turn-meta">本轮 {turn.totals.calls} 次 · {formatNumber(turn.totals.total)} tokens</span>
                </summary>
                <div className="trace-rows">
                  {turn.items.map(item => (
                    <button key={item.index} type="button" className={`trace-row${item.error ? ' failed' : ''}`} onClick={() => model.select(item.index)}
                      aria-label={`查看第 ${item.index + 1} 次调用：${item.label}`}>
                      <span className="trace-row-label">{item.error && <TriangleAlert size={13} aria-label="出错" />}{item.label}</span>
                      <span className="trace-row-meta">
                        {formatNumber(item.total_tokens)} tokens · {formatDuration(item.duration_ms)}
                        {item.tool_calls.length > 0 && <span className="trace-row-tools"><Wrench size={12} aria-hidden="true" />{item.tool_calls.join('、')}</span>}
                      </span>
                    </button>
                  ))}
                </div>
              </details>
            )
          })}
        </div>}
    </section>
  )
}

const CHANGE_LABELS: Record<MessageChange, string> = { same: '', new: '新增', changed: '有变化' }

/** 单条消息：长内容和系统提示词默认折叠，沿用上一次的消息也折叠，突出新增部分。 */
function TraceMessageItem({ message, order, change }: { message: TraceMessage; order: number; change: MessageChange | null }) {
  const text = messageText(message.content)
  const calls = message.tool_calls ?? []
  const open = message.role !== 'system' && change !== 'same' && text.length <= 1500
  const preview = text.replace(/\s+/g, ' ').slice(0, 60)
  return (
    <details className={`trace-message role-${message.role}${change && change !== 'same' ? ` change-${change}` : ''}`} open={open}>
      <summary>
        <span className="trace-message-order">{order}</span>
        <span className="trace-message-role">{roleLabel(message)}</span>
        {change && CHANGE_LABELS[change] && <span className={`trace-badge ${change}`}>{CHANGE_LABELS[change]}</span>}
        <span className="trace-message-preview">{preview || (calls.length ? calls.map(call => call.function?.name).join('、') : '（空）')}</span>
        <span className="trace-message-size">{formatNumber(text.length)} 字</span>
      </summary>
      <div className="trace-message-body">
        {message.role === 'tool' && message.tool_call_id && <div className="trace-meta-line">对应的工具调用 ID：{message.tool_call_id}</div>}
        {text && <pre>{text}</pre>}
        {calls.map((call, index) => <div key={call.id ?? index} className="trace-call">
          <div className="trace-call-name"><Wrench size={13} aria-hidden="true" />{call.function?.name ?? '工具'}</div>
          <pre>{prettyArguments(call.function?.arguments)}</pre>
        </div>)}
      </div>
    </details>
  )
}

/** 单次调用的大查看层：发出的消息、工具定义、模型返回、用量，可前后切换，Esc 关闭。 */
export function TraceDialog({ model }: { model: TraceViewModel }) {
  const summary = model.selected
  const { detail, diff } = model
  const [onlyChanged, setOnlyChanged] = useState(false)
  const dialog = useRef<HTMLDivElement | null>(null)
  const close = model.close

  useEffect(() => {
    const keydown = (event: KeyboardEvent) => { if (event.key === 'Escape') close() }
    document.addEventListener('keydown', keydown)
    dialog.current?.focus()
    return () => document.removeEventListener('keydown', keydown)
  }, [close])

  if (!summary) return null
  const messages = detail?.messages ?? []
  const shown = messages.map((message, index) => ({ message, index, change: diff?.changes[index] ?? null }))
    .filter(entry => !onlyChanged || entry.change !== 'same')
  const response = detail?.response
  const hint = CODE_HINTS[summary.code]

  return (
    <div className="trace-overlay" onClick={event => { if (event.target === event.currentTarget) close() }}>
      <div className="trace-dialog" role="dialog" aria-modal="true" aria-label={`模型调用详情：${summary.label}`} tabIndex={-1} ref={dialog}>
        <header className="trace-dialog-header">
          <div className="trace-dialog-title">
            <strong>#{summary.index + 1} {summary.label}</strong>
            <span>{summary.model} · {formatTime(summary.created_at)}</span>
          </div>
          <div className="trace-dialog-actions">
            <button type="button" onClick={model.showPrevious} disabled={!model.hasPrevious} aria-label="上一条调用"><ChevronLeft size={16} /><span className="trace-nav-text">上一条</span></button>
            <button type="button" onClick={model.showNext} disabled={!model.hasNext} aria-label="下一条调用"><span className="trace-nav-text">下一条</span><ChevronRight size={16} /></button>
            <button type="button" className="trace-close" onClick={close} aria-label="关闭调用详情"><X size={18} /></button>
          </div>
        </header>
        <div className="trace-dialog-body">
          <div className="trace-stats">
            <div><span>输入 tokens</span><strong>{formatNumber(summary.prompt_tokens)}</strong></div>
            <div><span>输出 tokens</span><strong>{formatNumber(summary.completion_tokens)}</strong></div>
            <div><span>合计</span><strong>{formatNumber(summary.total_tokens)}</strong></div>
            <div><span>耗时</span><strong>{formatDuration(summary.duration_ms)}</strong></div>
            <div><span>消息</span><strong>{summary.message_count} 条</strong></div>
          </div>

          <div className="trace-explain">
            <Info size={15} aria-hidden="true" />
            <div>
              {hint && <p>{hint}</p>}
              <p>模型自己不记得之前的对话，每次调用都要把下面这些消息完整地重新发一遍；输入 tokens 基本就是这些消息的长度。</p>
              {diff && describeDiff(diff, model.previous, summary.label).map(line => <p key={line}>{line}</p>)}
            </div>
          </div>

          {model.detailError ? <div className="trace-error">{model.detailError}</div> : !detail ? <div className="panel-value muted">正在读取完整内容…</div> : <>
            {detail.truncated && <div className="trace-meta-line">这条记录太大，保存时截断了过长的文字。</div>}
            <section className="trace-block">
              <div className="trace-block-heading">
                <h3>发给模型的消息（{messages.length} 条）</h3>
                {diff && model.previous && <label className="trace-toggle">
                  <input type="checkbox" checked={onlyChanged} onChange={event => setOnlyChanged(event.target.checked)} />只看新增和改动
                </label>}
              </div>
              <div className="trace-messages">
                {shown.map(entry => <TraceMessageItem key={`${summary.index}-${entry.index}`} message={entry.message} order={entry.index + 1} change={entry.change} />)}
                {!shown.length && <div className="panel-value muted">{onlyChanged ? '这次没有新增或改动的消息' : '没有消息'}</div>}
              </div>
            </section>

            {detail.tools.length > 0 && <details className="trace-block trace-fold">
              <summary><h3>工具定义（{detail.tools.length} 个）</h3><span className="trace-fold-note">模型据此知道能调用哪些工具、参数怎么填</span></summary>
              <div className="trace-tools">
                {detail.tools.map((tool, index) => <details key={tool.function?.name ?? index} className="trace-tool">
                  <summary><Wrench size={13} aria-hidden="true" /><strong>{tool.function?.name ?? '未命名工具'}</strong><span>{tool.function?.description ?? ''}</span></summary>
                  <pre>{JSON.stringify(tool.function?.parameters ?? tool, null, 2)}</pre>
                </details>)}
              </div>
            </details>}

            {detail.response_schema ? <details className="trace-block trace-fold">
              <summary><h3>要求的返回格式</h3><span className="trace-fold-note">结构化调用：模型必须按这个 JSON 结构回答</span></summary>
              <pre>{JSON.stringify(detail.response_schema, null, 2)}</pre>
            </details> : null}

            <section className="trace-block trace-response">
              <div className="trace-block-heading">
                <h3>模型的返回</h3>
                {response?.finish_reason && <span className="trace-fold-note">{FINISH_LABELS[response.finish_reason] ?? response.finish_reason}</span>}
              </div>
              {summary.error && <div className="trace-error"><TriangleAlert size={14} aria-hidden="true" />调用出错：{summary.error}</div>}
              {response?.reasoning_content && <details className="trace-message role-reasoning">
                <summary><span className="trace-message-role">思考过程</span><span className="trace-message-size">{formatNumber(response.reasoning_content.length)} 字</span></summary>
                <div className="trace-message-body"><pre>{response.reasoning_content}</pre></div>
              </details>}
              {response?.content ? <pre className="trace-answer">{response.content}</pre>
                : response && !response.tool_calls.length ? <div className="panel-value muted">（没有正文）</div> : null}
              {response && response.tool_calls.length > 0 && <div className="trace-response-calls">
                <div className="trace-meta-line">模型要调用 {response.tool_calls.length} 个工具，执行结果会作为「工具结果」消息出现在下一次调用里：</div>
                {response.tool_calls.map((call, index) => <div key={call.id ?? index} className="trace-call">
                  <div className="trace-call-name"><Wrench size={13} aria-hidden="true" />{call.name ?? '工具'}</div>
                  <pre>{prettyArguments(call.arguments)}</pre>
                </div>)}
              </div>}
            </section>
          </>}
        </div>
      </div>
    </div>
  )
}
