import { useState } from 'react'
import { ArrowUpRight, Ban, Bot, CalendarClock, Check, ChevronDown, ChevronLeft, CircleX, CodeXml, Gauge, History, LoaderCircle, MessageSquare, Moon, Play, RefreshCw, TriangleAlert, UserRound, Wrench, X } from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { foldDiff, lineDiff } from './lineDiff'
import { analyzerName, agentStatusLabels, bytesText, changeLabels, dreamStatusClass, dreamStatusText, isActive, numberText, ORGANIZER, roughText, shareText, STAGES, stageStates, timeText, toolExplain, triggerText, usageText } from './dreamText'
import type { DreamAgentState, DreamCheck, DreamDetail, DreamPageVersion, DreamPreflight, DreamStep, DreamSteps, DreamToolRecord, DreamUsage } from './types'
import type { DreamWorkspace } from './useDreamWorkspace'
import './dream.css'

const kindIcons = { code: CodeXml, agent: Bot, human: UserRound }
const triggerIcons: Record<string, typeof Play> = { schedule: CalendarClock, chat: MessageSquare }
/** 参数或结果超过这个长度就默认折叠。 */
const SHORT = 240

/** 一段可能很长的文字：短的直接显示，长的折叠起来。 */
function foldable(title: string, text: string, open = false) {
  if (!text) return null
  if (text.length <= SHORT && !text.includes('\n')) return <div className="dream-inline"><span>{title}</span><code>{text}</code></div>
  return <details className="memory-disclosure dream-fold" open={open}>
    <summary><span>{title}<small>{numberText(text.length)} 字</small></span><ChevronDown size={14} aria-hidden="true" /></summary>
    <pre>{text}</pre>
  </details>
}
const argumentText = (value: unknown) => typeof value === 'string' ? value : JSON.stringify(value, null, 2) ?? ''
const sumUsage = (steps: DreamStep[]): DreamUsage => steps.reduce((total, step) => ({
  input_tokens: total.input_tokens + (step.usage?.input_tokens || 0), output_tokens: total.output_tokens + (step.usage?.output_tokens || 0),
}), { input_tokens: 0, output_tokens: 0 })

function triggerTag(trigger?: string) {
  const Icon = (trigger && triggerIcons[trigger]) || UserRound
  return <span className="dream-tag"><Icon size={12} aria-hidden="true" />{triggerText(trigger)}</span>
}

/** 五个阶段的步骤条，标明哪几步是固定代码、哪几步是 Agent。dream 为空时只做流程说明。 */
function stageBar(dream: DreamDetail | null) {
  const states = dream ? stageStates(dream) : null
  return <div className="dream-flow">
    <ol className="dream-stages" aria-label="整理流程">
      {STAGES.map((stage, index) => {
        const Icon = kindIcons[stage.kind], state = states?.[index]
        return <li key={stage.id} className={`dream-stage ${stage.kind} ${state || ''}`} aria-current={state === 'current' ? 'step' : undefined}>
          <span className="dream-stage-top"><span className="dream-stage-index">{state === 'done' ? <Check size={13} aria-hidden="true" /> : state === 'failed' ? <X size={13} aria-hidden="true" /> : index + 1}</span>
            <strong>{stage.title}</strong>{state === 'current' && dream && isActive(dream) && <LoaderCircle className="dream-spin" size={13} aria-label="进行中" />}</span>
          <span className="dream-kind"><Icon size={12} aria-hidden="true" />{stage.kindLabel}</span>
          <span className="dream-stage-detail">{stage.detail}</span>
        </li>
      })}
    </ol>
    <p className="dream-legend"><span className="dream-legend-code"><CodeXml size={12} aria-hidden="true" />固定代码</span>每次都按同样的步骤执行，不调用模型。
      <span className="dream-legend-agent"><Bot size={12} aria-hidden="true" />Agent</span>由模型自己决定读什么、改什么，代码只负责给它工具、执行工具。</p>
  </div>
}

/** 记忆整理面板：发起、进度、过程回看、结果、切换与放弃、历史；所有操作交给 useDreamWorkspace。 */
export function DreamPanel({ dream, onOpenMemoryPage }: { dream: DreamWorkspace; onOpenMemoryPage?: (name: string) => void }) {
  const [confirmArchive, setConfirmArchive] = useState(false)
  return <section className="dream-panel" aria-label="整理记忆">
    <header className="dream-header">
      <div className="dream-title"><h2><Moon size={18} aria-hidden="true" />整理记忆</h2>
        <p>让几个 Agent 把最近的对话重新读一遍，在一份<strong>记忆库副本</strong>里补充、合并、更正。原记忆库全程不动，最后由你决定切换还是放弃。</p></div>
      <div className="memory-actions">
        <button onClick={dream.showNew} aria-pressed={dream.mode === 'new'}><Play size={14} aria-hidden="true" />发起整理</button>
        {dream.dreamId && <button onClick={() => dream.viewDream(dream.dreamId)} aria-pressed={dream.mode === 'detail'}><RefreshCw size={14} aria-hidden="true" />当前任务</button>}
        <button onClick={dream.showHistory} aria-pressed={dream.mode === 'history'}><History size={14} aria-hidden="true" />历史记录</button>
        <button onClick={dream.closePanel}><ChevronLeft size={14} aria-hidden="true" />返回记忆库</button>
      </div>
    </header>
    {dream.error && <div className="memory-notice memory-error" role="alert"><span>{dream.error}</span>
      {dream.conflictId && <button onClick={() => dream.viewDream(dream.conflictId)}>查看正在进行的整理</button>}</div>}
    {dream.notice && <div className="memory-notice memory-success" role="status">{dream.notice}</div>}
    <div className="dream-body">
      {dream.mode === 'new' && startView(dream)}
      {dream.mode === 'history' && historyView(dream)}
      {dream.mode === 'detail' && detailView(dream, confirmArchive, setConfirmArchive, onOpenMemoryPage)}
    </div>
  </section>
}

/** 发起前检查：记忆库多大、离上限多远、这次大概用多少 token；太大时说明为什么不能发起。结果没回来时先占住位置，页面不跳。 */
function preflightView(preflight: DreamPreflight | null, loading: boolean) {
  const heading = <div className="dream-section-heading"><h3><Gauge size={15} aria-hidden="true" />3. 发起前检查</h3>
    {loading && preflight && <span className="dream-hint"><LoaderCircle className="dream-spin" size={12} aria-hidden="true" />正在重新检查…</span>}</div>
  if (!preflight) return <section className="dream-section dream-preflight" aria-label="发起前检查" aria-busy={loading}>{heading}
    <p className="memory-muted dream-preflight-empty">{loading ? <><LoaderCircle className="dream-spin" size={12} aria-hidden="true" />正在检查记忆库大小和预估用量…</>
      : '暂时无法预估记忆库大小和用量，仍然可以发起；记忆库太大时发起会被拒绝并说明原因。'}</p>
  </section>
  const { store, limits, sessions, estimate } = preflight
  const share = shareText(store.tokens, limits.max_tokens)
  const reasons = preflight.messages.length || preflight.level !== 'blocked' ? preflight.messages : ['记忆库太大，超过了一次能整理的上限。']
  return <section className={`dream-section dream-preflight ${preflight.level}`} aria-label="发起前检查" aria-busy={loading}>{heading}
    <dl className="dream-preflight-facts">
      <div><dt>记忆库现在</dt><dd>{numberText(store.pages)} 页 · {bytesText(store.bytes)} · 约 {roughText(store.tokens)} token
        <small>上限约 {roughText(limits.max_tokens)} token{share ? `，已用 ${share}` : ''}</small></dd></div>
      <div><dt>这次预估用量</dt><dd>约 {roughText(estimate.input_tokens)} 输入 token
        <small>勾选的 {numberText(sessions.count)} 个会话约 {roughText(sessions.tokens)} token；这是粗略估计，实际可能相差数倍。</small></dd></div>
    </dl>
    <p className="dream-hint">超过 {numberText(limits.warn_pages)} 页或 {bytesText(limits.warn_bytes)} 会提醒；超过约 {roughText(limits.max_tokens)} token（模型一次最多能看约 {roughText(limits.context_tokens)} token）就不能发起。</p>
    {preflight.level !== 'ok' && !!reasons.length && <div className={`dream-warning${preflight.level === 'blocked' ? ' blocked' : ''}`} role={preflight.level === 'blocked' ? 'alert' : 'status'}>
      <TriangleAlert size={13} aria-hidden="true" /><div>{reasons.map((text, index) => <p key={index}>{text}</p>)}</div></div>}
  </section>
}

/** 发起：勾选会话、填写整理方向、看发起前检查。 */
function startView(dream: DreamWorkspace) {
  const running = dream.active && isActive(dream.active) ? dream.active : null
  const candidates = dream.candidates
  const blocked = dream.preflight?.level === 'blocked'
  return <>
    {running && <div className="memory-notice dream-running-banner" role="status"><span>有一次整理正在进行（{STAGES.find(stage => stage.id === running.stage)?.title || running.stage}阶段），同一时间只能跑一次。</span>
      <button onClick={() => dream.viewDream(running.id)}>查看进度<ArrowUpRight size={13} aria-hidden="true" /></button></div>}
    {stageBar(null)}
    <section className="dream-section" aria-label="选择会话">
      <div className="dream-section-heading"><h3>1. 选择要整理的会话</h3>
        {!!candidates?.length && <div className="memory-actions"><button onClick={() => dream.pickAll(true)}>全选</button><button onClick={() => dream.pickAll(false)}>全不选</button></div>}</div>
      <p className="dream-hint">默认勾选上次整理以来有更新的会话（没整理过就取最近 14 天）。每个勾选的会话会分到一个分析员。</p>
      {candidates === null ? <p className="memory-muted">正在读取会话…</p> : !candidates.length ? <p className="memory-muted">没有可以整理的会话：先在聊天里留下一些对话吧。</p>
        : <div className="dream-candidates">{candidates.map(item => <label key={item.id} className="dream-candidate">
          <input type="checkbox" checked={dream.picked.includes(item.id)} onChange={() => dream.togglePick(item.id)} />
          <span><strong>{item.title}</strong><small>{timeText(item.updated_at)} 更新 · {item.message_count} 条正文</small></span>
        </label>)}</div>}
    </section>
    <section className="dream-section" aria-label="整理方向">
      <label className="dream-field"><h3>2. 整理方向（可选）</h3>
        <textarea rows={3} maxLength={4000} value={dream.instructions} onChange={event => dream.setInstructions(event.target.value)}
          placeholder="例如：重点关注编码风格偏好；忽略一次性的调试记录。" /></label>
      <p className="dream-hint">会原样交给每个分析员和整理员。适合给整体方向，「把第几句改成什么」这类指令基本无效，逐句修改请直接编辑结果。</p>
    </section>
    {preflightView(dream.preflight, dream.preflightLoading)}
    <div className="memory-actions dream-start-actions">
      <button className="memory-primary-button" disabled={dream.mutating || !dream.picked.length || !!running || blocked} onClick={() => void dream.start()}>
        <Play size={14} aria-hidden="true" />{dream.mutating ? '正在发起…' : `开始整理（${dream.picked.length} 个会话）`}</button>
      {blocked ? <span className="memory-error-text">记忆库太大，现在不能发起：原因见上面的「发起前检查」，先删掉或合并一些页面再来。</span>
        : <span className="dream-hint">全程只改副本，原记忆库不受影响，日常的记忆提取也照常进行。</span>}
    </div>
  </>
}

/** 以前的整理任务，点开可回看进度、过程和结果。 */
function historyView(dream: DreamWorkspace) {
  return <section className="dream-section" aria-label="历史记录">
    <div className="dream-section-heading"><h3>以前的整理</h3>
      <label className="dream-check"><input type="checkbox" checked={dream.showArchived} onChange={event => dream.setShowArchived(event.target.checked)} />显示已放弃的</label></div>
    {dream.history === null ? <p className="memory-muted">正在读取…</p> : !dream.history.length ? <p className="memory-muted">还没有整理过记忆。</p>
      : <div className="dream-history">{dream.history.map(item => <button key={item.id} className="dream-history-item" onClick={() => dream.viewDream(item.id)}>
        <span className="dream-history-line"><strong>{timeText(item.created_at)}</strong>{triggerTag(item.trigger)}<span className={dreamStatusClass(item)}>{dreamStatusText(item)}</span></span>
        <span className="dream-history-meta">{item.session_count} 个会话 · {usageText(item.usage)}
          {item.check ? ` · 新增 ${item.check.added.length} · 修改 ${item.check.changed.length} · 删除 ${item.check.removed.length} · 合并 ${Object.keys(item.check.merged).length}` : ''}</span>
        {item.instructions && <span className="dream-history-meta">方向：{item.instructions}</span>}
        {item.partial_reason && <span className="dream-partial-text">只完成了一部分：{item.partial_reason}</span>}
        {item.error && <span className="memory-error-text">{item.error}</span>}
      </button>)}</div>}
  </section>
}

/** 一个 Agent 的卡片：状态、步数、总结；点开回看过程。note 是额外的说明（比如整理员没跑完）。 */
function agentCard(dream: DreamWorkspace, name: string, title: string, state: DreamAgentState, extra?: string, note?: string) {
  const opened = dream.agent === name
  return <div className={`dream-agent ${state.status}`} key={name}>
    <button className="dream-agent-button" aria-expanded={opened} onClick={() => dream.openAgent(name)}>
      <span className="dream-agent-line"><Bot size={15} aria-hidden="true" /><code>{name}</code><strong>{title}</strong></span>
      <span className="dream-agent-meta"><span className={`dream-status ${state.status}`}>{state.status === 'running' && <LoaderCircle className="dream-spin" size={12} aria-hidden="true" />}{agentStatusLabels[state.status] || state.status}</span>
        <span>{state.steps || 0} 步</span>{state.changes !== undefined && <span>改动 {state.changes} 次</span>}{extra && <span>{extra}</span>}
        <span className="dream-agent-open">{opened ? '收起过程' : '回看过程'}<ChevronDown size={13} aria-hidden="true" /></span></span>
    </button>
    {note && <p className="dream-agent-note"><TriangleAlert size={12} aria-hidden="true" />{note}</p>}
    {state.summary && <p className="dream-agent-summary">{state.summary}</p>}
    {state.error && <p className="memory-error-text">{state.error}</p>}
    {opened && stepsView(dream, state)}
  </div>
}

/** 某次整理的进度、Agent、结果和决定。 */
function detailView(dream: DreamWorkspace, confirmArchive: boolean, setConfirmArchive: (value: boolean) => void, onOpenMemoryPage?: (name: string) => void) {
  const detail = dream.detail
  if (!detail) return <p className="memory-muted">正在读取这次整理…</p>
  const running = isActive(detail)
  const finished = detail.sessions.filter(session => !['pending', 'running'].includes(session.status)).length
  const busy = detail.sessions.filter(session => session.status === 'running').length
  const decidable = detail.status === 'completed' && !detail.applied_at && !detail.archived_at
  const organizerNote = detail.organizer.status === 'incomplete' ? '步数用完了，没有整理完；它已经做完的改动保留在副本里。'
    : detail.organizer.status === 'failed' && detail.status === 'completed' ? '中途出错，没有整理完；它已经做完的改动保留在副本里。' : undefined
  return <>
    <section className="dream-summary" aria-label="任务概况">
      <div className="dream-summary-line"><span className={dreamStatusClass(detail)}>{running && <LoaderCircle className="dream-spin" size={13} aria-hidden="true" />}{dreamStatusText(detail)}</span>
        {triggerTag(detail.trigger)}<span>开始于 {timeText(detail.created_at)}</span>{detail.ended_at && <span>结束于 {timeText(detail.ended_at)}</span>}</div>
      <div className="dream-summary-line"><span>累计用量：{usageText(detail.usage)}</span><span className="dream-hint">每个 Agent 跑完才计入；运行中的用量可以在它的过程回看里看到。</span></div>
      {detail.instructions && <p className="dream-hint">整理方向：{detail.instructions}</p>}
      {detail.error && <p className="memory-error-text" role="alert">失败原因：{detail.error}</p>}
      {running && <div className="memory-actions">
        <button className="memory-danger-button" disabled={dream.mutating || !!detail.cancel_requested} onClick={() => void dream.cancel()}><Ban size={14} aria-hidden="true" />{detail.cancel_requested ? '正在取消…' : '取消整理'}</button>
        <span className="dream-hint">每 2 秒自动刷新进度。</span></div>}
    </section>
    {stageBar(detail)}
    <section className="dream-section" aria-label="分析员">
      <div className="dream-section-heading"><h3><Bot size={15} aria-hidden="true" />分析员 · 每个会话一个</h3>
        <span className="dream-hint">完成 {finished} / {detail.sessions.length}{busy ? ` · ${busy} 个正在运行` : ''}</span></div>
      <p className="dream-hint">每个分析员都是全新的上下文，只看分给自己的那一个会话，互相看不到对方的上下文；同一组的分析员同时运行，改的是同一份副本。</p>
      <div className="dream-agents">{detail.sessions.map((session, index) =>
        agentCard(dream, analyzerName(session, index), session.title, session, session.message_count !== undefined ? `${session.message_count} 条正文` : undefined))}</div>
    </section>
    <section className="dream-section" aria-label="整理员">
      <div className="dream-section-heading"><h3><Bot size={15} aria-hidden="true" />整理员 · 只有一个</h3></div>
      <p className="dream-hint">所有分析员跑完后才开始。它拿到的是分析员们的总结，看不到会话原文；它没有删除工具，要删一页只能标记「已合并」，真正删除交给后面的代码检查。</p>
      <div className="dream-agents">{agentCard(dream, ORGANIZER, '统一整理整个副本', detail.organizer, undefined, organizerNote)}</div>
    </section>
    <section className="dream-section" aria-label="整理结果">
      <div className="dream-section-heading"><h3><CodeXml size={15} aria-hidden="true" />结果 · 代码检查后</h3>
        {detail.check?.page_count !== undefined && <span className="dream-hint">整理前 {detail.check.base_page_count} 页 → 整理后 {detail.check.page_count} 页</span>}</div>
      {detail.status === 'completed' && detail.partial_reason && <div className="dream-warning dream-partial" role="status">
        <TriangleAlert size={13} aria-hidden="true" /><div><p><strong>这次整理只完成了一部分</strong>：{detail.partial_reason}</p>
          <p>分析员的结果和整理员已完成的部分仍然可以检查和切换；没整理完的地方（比如重复的页面）可能还在。</p></div></div>}
      {detail.archived_at ? <p className="memory-muted">这次整理已放弃，副本已删除，只保留下面的统计。</p> : null}
      {detail.check ? checkView(dream, detail.check, !detail.archived_at, onOpenMemoryPage)
        : <p className="memory-muted">{running ? '检查阶段完成后，这里会列出新增、修改、删除和合并的页面。' : '这次整理没有走到检查阶段，没有结果可看。'}</p>}
    </section>
    {decidable && <section className="dream-section dream-decide" aria-label="切换或放弃">
      <div className="dream-section-heading"><h3><UserRound size={15} aria-hidden="true" />你来决定</h3></div>
      <p className="dream-hint">满意就切换：新库替换现在的记忆库，切换前会自动保存一份整库版本，之后能在「版本与恢复」里整体退回。不满意就放弃：删除副本，原记忆库保持不变。</p>
      {dream.preview ? <div className="memory-notice memory-delete-confirm dream-confirm" role="alertdialog" aria-label="确认切换">
        <p><strong>切换到这次整理出的新库？</strong></p>
        {dream.preview.changed_since_start.length ? <>
          <p>整理期间，原记忆库里有 {dream.preview.changed_since_start.length} 个页面新增或修改过。它们会<strong>一并带上</strong>（同名页面以原库为准）：</p>
          <ul className="dream-name-list">{dream.preview.changed_since_start.map(name => <li key={name}>{name}</li>)}</ul></>
          : <p>整理期间原记忆库没有新增或修改页面。</p>}
        {!!dream.preview.deleted_since_start.length && <p>整理期间你删除过 {dream.preview.deleted_since_start.length} 个页面（{dream.preview.deleted_since_start.join('、')}），切换后它们不会回来。</p>}
        <p>注意：你之后删除或编辑聊天消息时，做梦从这条消息整理出的内容<strong>不会自动撤销</strong>，需要手动编辑页面或整库退回。</p>
        <p>切换前会自动保存为「记忆整理前自动保存」，不满意可以在「版本与恢复」里整体退回。</p>
        <div className="memory-actions"><button className="memory-primary-button" disabled={dream.mutating} onClick={() => void dream.confirmApply()}>确认切换</button>
          <button disabled={dream.mutating} onClick={dream.cancelApply}>再想想</button></div>
      </div> : confirmArchive ? <div className="memory-notice memory-delete-confirm" role="alertdialog" aria-label="确认放弃">
        <p>放弃这次整理？副本和过程记录会被删除，无法再回看过程；原记忆库不受影响。</p>
        <div className="memory-actions"><button className="memory-danger-button" disabled={dream.mutating} onClick={() => { setConfirmArchive(false); void dream.archive() }}>确认放弃</button>
          <button onClick={() => setConfirmArchive(false)}>取消</button></div>
      </div> : <div className="memory-actions">
        <button className="memory-primary-button" disabled={dream.mutating} onClick={() => void dream.prepareApply()}><Check size={14} aria-hidden="true" />切换到新库…</button>
        <button className="memory-danger-button" disabled={dream.mutating} onClick={() => setConfirmArchive(true)}><CircleX size={14} aria-hidden="true" />放弃这次整理</button>
      </div>}
    </section>}
    {detail.applied_at && <p className="memory-notice memory-success">已于 {timeText(detail.applied_at)} 切换到新库。不满意可以在「版本与恢复」里退回到「记忆整理前自动保存」那个版本。</p>}
  </>
}

/** 检查结果：页面变化列表、检查发现的问题，点开某页看新旧对比。 */
function checkView(dream: DreamWorkspace, check: DreamCheck, browsable: boolean, onOpenMemoryPage?: (name: string) => void) {
  const merged = Object.entries(check.merged)
  const groups: [string, string, string[]][] = [
    ['added', '新增', check.added], ['changed', '修改', check.changed], ['removed', '删除', check.removed],
  ]
  const pageButton = (name: string, label: string) => browsable
    ? <button key={name} className={dream.pageName === name ? 'selected' : ''} aria-pressed={dream.pageName === name} onClick={() => dream.openPage(name)}>{label}<ArrowUpRight size={12} aria-hidden="true" /></button>
    : <span key={name}>{label}</span>
  const empty = !check.added.length && !check.changed.length && !check.removed.length && !merged.length
  return <>
    {empty ? <p className="memory-muted">新库和整理前完全一样，没有页面变化。</p> : <div className="dream-changes">
      {groups.filter(([, , names]) => names.length).map(([kind, label, names]) => <div key={kind} className={`dream-change-group ${kind}`}>
        <span className="dream-change-label">{label} {names.length}</span><div className="dream-change-pages">{names.map(name => pageButton(name, name))}</div></div>)}
      {!!merged.length && <div className="dream-change-group merged"><span className="dream-change-label">合并 {merged.length}</span>
        <div className="dream-change-pages">{merged.map(([from, to]) => pageButton(from, `${from} → ${to}`))}</div></div>}
    </div>}
    {!!check.problems.length && <div className="dream-problems"><h4><TriangleAlert size={14} aria-hidden="true" />检查发现的问题 {check.problems.length}</h4>
      {check.problems.map((problem, index) => <div key={index} className={`dream-problem ${problem.level}`}>
        <strong>{problem.page}</strong><span>{problem.level === 'error' ? '已自动处理' : '提醒'} · {problem.detail}</span></div>)}</div>}
    {browsable && dream.pageName && pageView(dream, check, onOpenMemoryPage)}
  </>
}

const sameVersion = (a: DreamPageVersion, b: DreamPageVersion) => JSON.stringify(a) === JSON.stringify(b)

/** 一页的新旧对比：整理前 → 整理后，逐行标出增删；属性变化单独列出。 */
function pageView(dream: DreamWorkspace, check: DreamCheck, onOpenMemoryPage?: (name: string) => void) {
  const page = dream.page, name = dream.pageName
  const mergedTo = check.merged[name]
  const kind = check.added.includes(name) ? '新增' : check.removed.includes(name) ? '删除' : mergedTo ? `已合并到「${mergedTo}」` : check.changed.includes(name) ? '修改' : ''
  return <div className="dream-page memory-source-body" aria-label={`页面对比：${name}`}>
    <div className="dream-section-heading"><h4>{name}{kind && <span className="dream-tag">{kind}</span>}</h4>
      <div className="memory-actions">
        {mergedTo && <button onClick={() => dream.openPage(mergedTo)}>看目标页<ArrowUpRight size={12} aria-hidden="true" /></button>}
        {page?.current && onOpenMemoryPage && <button onClick={() => onOpenMemoryPage(name)}>在记忆库中打开<ArrowUpRight size={12} aria-hidden="true" /></button>}
        <button onClick={dream.closePage}><X size={12} aria-hidden="true" />关闭对比</button></div></div>
    {!page ? <p className="memory-muted">正在读取…</p> : <>
      {page.before && !sameVersion(page.before, page.current) && <p className="dream-warning"><TriangleAlert size={13} aria-hidden="true" />{page.current
        ? '整理期间原记忆库里的这一页又被改过。切换时会以原库的最新内容为准，把它一并带上。'
        : '整理期间这一页已从原记忆库里删除。'}</p>}
      {metaView(page.before, page.new)}
      {page.before && page.new ? diffView(page.before.content, page.new.content)
        : page.new ? <p className="dream-hint">整理前没有这一页，下面是新建的全文。</p>
        : <p className="dream-hint">新库里没有这一页{mergedTo ? `，内容已并进「${mergedTo}」` : ''}。下面是整理前的全文。</p>}
      {(page.new || page.before) && <details className="memory-disclosure dream-fold" open={!(page.before && page.new)}>
        <summary><span>{page.new ? '整理后的全文' : '整理前的全文'}</span><ChevronDown size={14} aria-hidden="true" /></summary>
        <div className="markdown-body dream-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]}>{(page.new || page.before)!.content}</ReactMarkdown></div>
      </details>}
    </>}
  </div>
}

/** 摘要、标签、关联的变化。 */
function metaView(before: DreamPageVersion, after: DreamPageVersion) {
  if (!before || !after) return null
  const rows = ([['摘要', before.description, after.description], ['标签', before.tags.join('、'), after.tags.join('、')],
    ['关联', before.related.join('、'), after.related.join('、')]] as const).filter(([, a, b]) => a !== b)
  if (!rows.length) return null
  return <div className="dream-meta-diff">{rows.map(([label, a, b]) => <div key={label}><span>{label}</span><del>{a || '（空）'}</del><ins>{b || '（空）'}</ins></div>)}</div>
}

/** 逐行差异：未改动的大段折叠，只留改动附近三行。 */
function diffView(before: string, after: string) {
  const lines = lineDiff(before, after)
  if (lines.every(line => line.kind === 'same')) return <p className="dream-hint">正文没有变化。</p>
  const added = lines.filter(line => line.kind === 'add').length, removed = lines.filter(line => line.kind === 'del').length
  return <>
    <h4>正文差异<small>+{added} 行 / −{removed} 行</small></h4>
    <pre className="dream-diff">{foldDiff(lines).map((chunk, index) => chunk.kind === 'skip'
      ? <span key={index} className="dream-diff-line skip">… 省略 {chunk.count} 行未改动 …</span>
      : <span key={index} className={`dream-diff-line ${chunk.kind}`}>{chunk.kind === 'add' ? '+ ' : chunk.kind === 'del' ? '- ' : '  '}{chunk.text}</span>)}</pre>
  </>
}

/** 过程回看：开局上下文 + 每一步「模型说了什么 → 调了哪些工具 → 工具返回了什么」。 */
function stepsView(dream: DreamWorkspace, state: DreamAgentState) {
  if (dream.stepsState === 'loading') return <div className="dream-steps"><p className="memory-muted">正在读取过程记录…</p></div>
  if (dream.stepsState === 'missing' || !dream.steps) {
    const text = state.status === 'skipped' ? '这个会话没有可读的正文，没有为它运行分析员。'
      : dream.detail?.archived_at ? '这次整理已放弃，过程记录已随副本删除。'
      : state.status === 'pending' || state.status === 'running' ? '还没开始：这个 Agent 还在排队，或正在等模型回复第一步。开始后这里会自动刷新。'
      : '没有找到这个 Agent 的过程记录。'
    return <div className="dream-steps"><p className="memory-muted">{text}</p></div>
  }
  const record: DreamSteps = dream.steps
  const usage = record.usage || sumUsage(record.steps)
  const recording = !record.status || record.status === 'running'
  return <div className="dream-steps" aria-label="过程回看">
    <p className="dream-hint dream-loop">Agent 是一个循环：每一步调用一次模型。模型要用工具，代码就执行工具、把结果交回模型，进入下一步；模型不再调用工具时循环结束，最后那段话就是它的总结。</p>
    <div className="dream-context"><h4>开局上下文 · 模型一开始看到的全部内容</h4>
      {record.system_prompt ? <details className="memory-disclosure dream-fold"><summary><span>系统提示词（角色规则）<small>{numberText(record.system_prompt.length)} 字</small></span><ChevronDown size={14} aria-hidden="true" /></summary><pre>{record.system_prompt}</pre></details>
        : <p className="dream-hint">这条记录较早，没有保存系统提示词。</p>}
      <details className="memory-disclosure dream-fold"><summary><span>任务说明（这次交给它的具体任务）<small>{numberText(record.task.length)} 字</small></span><ChevronDown size={14} aria-hidden="true" /></summary><pre>{record.task}</pre></details>
      {!!record.available_tools?.length && <div className="dream-tools-available"><span>它能用的工具{record.max_steps ? `（最多 ${record.max_steps} 步）` : ''}：</span>
        {record.available_tools.map(name => <code key={name} title={toolExplain[name]}>{name}</code>)}</div>}
    </div>
    <div className="dream-summary-line"><span>{record.steps.length} 步</span><span>{usageText(usage)}</span>
      {recording && <span className="dream-hint"><LoaderCircle className="dream-spin" size={12} aria-hidden="true" />运行中，每 2 秒自动刷新</span>}</div>
    {!record.steps.length && <p className="memory-muted">还没有完成第一步：正在等模型回复。</p>}
    <ol className="dream-step-list">{record.steps.map(step => stepView(step))}</ol>
    {(record.summary || record.error) && <div className="dream-final"><h4>最终结果</h4>{record.summary && <p>{record.summary}</p>}{record.error && <p className="memory-error-text">{record.error}</p>}</div>}
    {!!record.changes?.length && <div className="dream-tools-available"><span>它改过的页面：</span>
      {record.changes.map((change, index) => <code key={index}>{changeLabels[change.action] || change.action} · {change.page}</code>)}</div>}
  </div>
}

function stepView(step: DreamStep) {
  return <li key={step.index} className="dream-step">
    <div className="dream-step-head"><strong>第 {step.index} 步</strong>{step.usage && <span>{usageText(step.usage)}</span>}</div>
    {step.reasoning && foldable('模型的思考过程', step.reasoning)}
    <div className="dream-said"><span className="dream-said-label"><Bot size={13} aria-hidden="true" />模型说</span>
      {step.content.trim() ? <div className="markdown-body dream-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]}>{step.content}</ReactMarkdown></div>
        : <span className="memory-muted">（没有文字，直接调用工具）</span>}</div>
    {step.tools.length ? step.tools.map((tool, index) => toolView(tool, index))
      : <p className="dream-hint dream-end"><Check size={13} aria-hidden="true" />没有调用工具 → 循环结束，上面这段话就是它的总结。</p>}
  </li>
}

function toolView(tool: DreamToolRecord, index: number) {
  return <div key={index} className={`dream-tool ${tool.result.startsWith('错误') ? 'failed' : ''}`}>
    <span className="dream-tool-name"><Wrench size={13} aria-hidden="true" />调用工具 <code>{tool.name}</code>{toolExplain[tool.name] && <small>{toolExplain[tool.name]}</small>}</span>
    {(() => { const text = argumentText(tool.arguments); return foldable('参数', text, text.length <= 600) })()}
    {foldable('工具返回', tool.result)}
  </div>
}
