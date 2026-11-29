/** 记忆整理（做梦）的接口数据，字段与后端 dream.json、steps/<Agent>.json 对应；较新的字段都是可选的，旧记录缺了也能显示。 */
export type DreamStatus = 'pending' | 'running' | 'completed' | 'failed' | 'canceled'
export type DreamStage = 'prepare' | 'analyze' | 'organize' | 'check' | 'done'
/** 谁发起的：手动、定时、在对话里触发；旧记录没有这个字段时按手动处理。 */
export type DreamTrigger = 'manual' | 'schedule' | 'chat'
export type DreamUsage = { input_tokens: number; output_tokens: number }
export type DreamProblem = { level: string; page: string; detail: string }
/** 代码检查的结果：新库和整理前相比的变化，以及检查发现的问题。 */
export type DreamCheck = {
  added: string[]; removed: string[]; changed: string[]; merged: Record<string, string>; problems: DreamProblem[]
  page_count?: number; base_page_count?: number
}
/** 一个 Agent（分析员或整理员）在任务记录里的进度。 */
export type DreamAgentState = { status: string; steps: number; summary?: string; error?: string | null; changes?: number }
export type DreamSessionState = DreamAgentState & { id: string; title: string; message_count?: number; agent?: string }

/** 列表接口和 /status 里的 dream 只带摘要，没有每个会话的进度。 */
export type DreamSummary = {
  id: string; status: DreamStatus; stage: DreamStage; instructions: string; trigger?: DreamTrigger
  created_at: string; ended_at: string | null; applied_at: string | null; archived_at: string | null
  usage: DreamUsage; error: string | null; session_count: number; check: DreamCheck | null
  /** 有值表示只完成了一部分（status 仍是 completed，照常检查和切换），内容是后端写好的中文原因；旧记录没有这个字段。 */
  partial_reason?: string | null
}
/** 详情：完整的 dream.json。 */
export type DreamDetail = Omit<DreamSummary, 'session_count'> & {
  sessions: DreamSessionState[]; organizer: DreamAgentState
  base_revisions?: Record<string, number>; deleted_pages?: string[]; cancel_requested?: boolean
  applied?: { restored: string[]; kept: string[]; removed: string[]; requeued: string[]; backup: string }
}
export type DreamCandidate = { id: string; title: string; updated_at: string; message_count: number; selected: boolean }
/** 发起前预检：blocked 表示记忆库太大、发起会被拒绝；warn 超过提醒线但仍可发起；messages 是后端写好的中文原因。 */
export type DreamPreflightLevel = 'ok' | 'warn' | 'blocked'
/** store 是现在的记忆库大小；limits 里 max_tokens 是拒绝线（模型上下文上限 context_tokens 的一个比例）；estimate 只是量级估计。 */
export type DreamPreflight = {
  level: DreamPreflightLevel; messages: string[]
  store: { pages: number; bytes: number; tokens: number }
  limits: { warn_pages: number; warn_bytes: number; max_tokens: number; context_tokens: number }
  sessions: { count: number; tokens: number }
  estimate: { input_tokens: number }
}

/** 过程记录里的一次工具调用；result 过长时后端已截断。 */
export type DreamToolRecord = { name: string; arguments: unknown; result: string }
/** 一步 = 调一次模型：模型说了什么、调了哪些工具、工具返回了什么。usage / reasoning 是后来加的字段。 */
export type DreamStep = { index: number; content: string; tools: DreamToolRecord[]; usage?: DreamUsage; reasoning?: string }
export type DreamSteps = {
  role: string; task: string; steps: DreamStep[]
  status?: string; summary?: string; error?: string | null; usage?: DreamUsage; changes?: { action: string; page: string }[]
  system_prompt?: string; available_tools?: string[]; max_steps?: number
}
export type DreamPageVersion = { content: string; description: string; tags: string[]; related: string[] } | null
/** new 是整理后的新库，before 是开始整理时的原库，current 是现在的原库（整理期间可能又被改过）。 */
export type DreamPage = { name: string; new: DreamPageVersion; before: DreamPageVersion; current: DreamPageVersion }
export type DreamApplyPreview = { changed_since_start: string[]; deleted_since_start: string[]; check: DreamCheck | null }
export type DreamApplyResult = { restored: string[]; kept: string[]; removed: string[]; requeued: string[]; backup: { id: string } }
