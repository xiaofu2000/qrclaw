/** 按行比较两段正文：same 两边都有，del 只在旧版里，add 只在新版里。 */
export type DiffLine = { kind: 'same' | 'add' | 'del'; text: string }
/** 连续的未改动行折叠成一段，只保留改动附近的上下文。 */
export type DiffChunk = DiffLine | { kind: 'skip'; count: number }

/** 超过这个规模（行数相乘）就不做逐行对比，直接整段显示旧版删除、新版新增。 */
const MAX_CELLS = 4_000_000

/** 最长公共子序列求逐行差异；先去掉相同的开头和结尾，常见的小改动几乎不花时间。 */
export function lineDiff(before: string, after: string): DiffLine[] {
  const a = before.split('\n'), b = after.split('\n')
  let head = 0
  while (head < a.length && head < b.length && a[head] === b[head]) head++
  let tail = 0
  while (tail < a.length - head && tail < b.length - head && a[a.length - 1 - tail] === b[b.length - 1 - tail]) tail++
  const left = a.slice(head, a.length - tail), right = b.slice(head, b.length - tail)
  const same = (lines: string[]) => lines.map(text => ({ kind: 'same' as const, text }))
  const middle: DiffLine[] = []
  if (left.length * right.length > MAX_CELLS) {
    middle.push(...left.map(text => ({ kind: 'del' as const, text })), ...right.map(text => ({ kind: 'add' as const, text })))
  } else {
    // lengths[i][j]：left[i:] 和 right[j:] 的最长公共子序列长度。
    const lengths = Array.from({ length: left.length + 1 }, () => new Uint32Array(right.length + 1))
    for (let i = left.length - 1; i >= 0; i--) {
      for (let j = right.length - 1; j >= 0; j--) {
        lengths[i][j] = left[i] === right[j] ? lengths[i + 1][j + 1] + 1 : Math.max(lengths[i + 1][j], lengths[i][j + 1])
      }
    }
    let i = 0, j = 0
    while (i < left.length || j < right.length) {
      if (i < left.length && j < right.length && left[i] === right[j]) { middle.push({ kind: 'same', text: left[i] }); i++; j++ }
      // 同样长时先删后增，读起来是「旧的这行 → 换成新的这行」。
      else if (i < left.length && (j === right.length || lengths[i + 1][j] >= lengths[i][j + 1])) { middle.push({ kind: 'del', text: left[i] }); i++ }
      else { middle.push({ kind: 'add', text: right[j] }); j++ }
    }
  }
  return [...same(a.slice(0, head)), ...middle, ...same(a.slice(a.length - tail))]
}

/** 只保留改动前后 context 行，其余未改动的行折叠成「省略 N 行」。 */
export function foldDiff(lines: DiffLine[], context = 3): DiffChunk[] {
  const keep = lines.map(() => false)
  lines.forEach((line, index) => {
    if (line.kind === 'same') return
    for (let k = Math.max(0, index - context); k <= Math.min(lines.length - 1, index + context); k++) keep[k] = true
  })
  const chunks: DiffChunk[] = []
  let skipped = 0
  lines.forEach((line, index) => {
    if (keep[index]) {
      if (skipped) { chunks.push({ kind: 'skip', count: skipped }); skipped = 0 }
      chunks.push(line)
    } else skipped++
  })
  if (skipped) chunks.push({ kind: 'skip', count: skipped })
  return chunks
}
