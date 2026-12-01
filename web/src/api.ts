// Talks to `rag serve`. The server streams one JSON object per line (see server.py).

export interface Source {
  n: number
  title: string
  file: string
  page: number
  year: number | null
  score: number
  text: string
}

export type StreamEvent =
  | { type: 'sources'; sources: Source[] }
  | { type: 'token'; text: string }
  | { type: 'error'; message: string }
  | { type: 'done' }

/** Ask a question and yield events as they arrive. Throws if the request itself fails. */
export async function* askStream(
  question: string,
  signal: AbortSignal,
): AsyncGenerator<StreamEvent> {
  const response = await fetch('/api/ask', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ question }),
    signal,
  })
  if (!response.ok || !response.body) throw new Error(await errorMessage(response))

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  // A network read can end mid-line, so keep the unfinished tail until the next read.
  let pending = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    pending += value
    const lines = pending.split('\n')
    pending = lines.pop() ?? ''
    for (const line of lines) if (line.trim()) yield parseEvent(line)
  }
  if (pending.trim()) yield parseEvent(pending)
}

async function errorMessage(response: Response): Promise<string> {
  try {
    const body: unknown = await response.json()
    if (isRecord(body) && typeof body.detail === 'string') return body.detail
  } catch {
    // Not JSON (for example a proxy error page). Fall through to the status line.
  }
  return `Server error ${response.status}. Is \`rag serve\` running?`
}

function parseEvent(line: string): StreamEvent {
  const data: unknown = JSON.parse(line)
  if (!isRecord(data)) throw new Error(`Bad stream line: ${line}`)
  switch (data.type) {
    case 'sources':
      if (Array.isArray(data.sources) && data.sources.every(isSource))
        return { type: 'sources', sources: data.sources }
      break
    case 'token':
      if (typeof data.text === 'string') return { type: 'token', text: data.text }
      break
    case 'error':
      if (typeof data.message === 'string') return { type: 'error', message: data.message }
      break
    case 'done':
      return { type: 'done' }
  }
  throw new Error(`Bad stream line: ${line}`)
}

function isSource(value: unknown): value is Source {
  return (
    isRecord(value) &&
    typeof value.n === 'number' &&
    typeof value.title === 'string' &&
    typeof value.file === 'string' &&
    typeof value.page === 'number' &&
    (value.year === null || typeof value.year === 'number') &&
    typeof value.score === 'number' &&
    typeof value.text === 'string'
  )
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}
