export type HighlightPart = { text: string; hit: boolean }

/** 按关键词（不区分大小写）把文字切成「命中 / 没命中」的片段，用于高亮显示。 */
export function splitHighlight(text: string, terms: string[]): HighlightPart[] {
  const words = terms.filter(Boolean).sort((a, b) => b.length - a.length)
  if (!text || !words.length) return [{ text, hit: false }]
  const pattern = new RegExp(`(${words.map(word => word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|')})`, 'gi')
  const lowered = words.map(word => word.toLowerCase())
  return text.split(pattern).filter(Boolean).map(part => ({ text: part, hit: lowered.includes(part.toLowerCase()) }))
}
