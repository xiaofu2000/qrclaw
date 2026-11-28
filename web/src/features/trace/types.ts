/** 运行轨迹：每次调用模型的一条记录。字段与 /v1/sessions/{id}/traces 接口一致。 */
export type TraceSummary = {
  index: number
  created_at: string
  /** 调用方的中文标签，如「ReAct 第 2 步」「上下文压缩」。 */
  label: string
  /** 调用方的固定英文代码，如 react、compress、router。 */
  code: string
  model: string
  duration_ms: number
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
  message_count: number
  tool_count?: number
  /** 模型这次要求调用的工具名。 */
  tool_calls: string[]
  /** 所属一轮对话：当时最后一条用户消息的 uuid。 */
  turn_id: string | null
  error: string | null
}

export type TraceList = { items: TraceSummary[]; total: number }

/** 发给模型的一条消息，按 OpenAI 格式；content 可能是文字或多段内容。 */
export type TraceMessage = {
  role: string
  content?: unknown
  tool_calls?: Array<{ id?: string; function?: { name?: string; arguments?: string } }>
  tool_call_id?: string
  name?: string
  [key: string]: unknown
}

export type TraceToolDefinition = {
  type?: string
  function?: { name?: string; description?: string; parameters?: unknown }
  [key: string]: unknown
}

export type TraceToolCall = { id: string | null; name: string | null; arguments: string }

export type TraceDetail = TraceSummary & {
  session_id?: string
  messages: TraceMessage[]
  tools: TraceToolDefinition[]
  options?: { json_mode?: boolean; temperature?: number | null; stream?: boolean }
  /** 结构化调用（路由、重新规划）要求模型返回的 JSON 结构。 */
  response_schema?: unknown
  response: {
    content: string
    reasoning_content: string | null
    tool_calls: TraceToolCall[]
    finish_reason: string | null
  } | null
  /** 记录过大时，过长的文字被截断保存。 */
  truncated?: boolean
}

/** 和上一次同类调用相比，这条消息的状态。 */
export type MessageChange = 'same' | 'new' | 'changed'

export type MessageDiff = {
  changes: MessageChange[]
  kept: number
  added: number
  changed: number
  removed: number
}

export type TraceTurn = {
  turnId: string | null
  /** 从 1 开始的轮次序号。 */
  number: number
  items: TraceSummary[]
  totals: TraceTotals
}

export type TraceTotals = { calls: number; prompt: number; completion: number; total: number; durationMs: number }
