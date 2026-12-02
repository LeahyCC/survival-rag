// Talks to `rag picker` (src/survival_rag/picker/server.py). Every reply is checked on arrival, so a
// wrong shape fails loudly here and not as a blank table somewhere else.

export type Status = 'staged' | 'approved' | 'rejected'
export type JobStatus = 'running' | 'done' | 'blocked' | 'failed'
export type EventKind = 'fetched' | 'skipped' | 'blocked'
export type Counts = Record<Status, number>

// The same limits as config.py (PICKER_MAX_PAGES_LIMIT and PICKER_MAX_DEPTH_LIMIT), only so the form
// can say them. The server is the one that enforces them.
export const MAX_PAGES_LIMIT = 500
export const MAX_DEPTH_LIMIT = 5
export const DEFAULT_MAX_PAGES = 25
export const DEFAULT_MAX_DEPTH = 2
export const PAGE_SIZE = 50

export interface PageSummary {
  id: number
  url: string
  title: string
  status: Status
  fetchedAt: string
  jobId: number | null
  duplicateOf: number | null
  nearDuplicateOf: number | null
  nearDuplicateScore: number | null
}

export interface Section {
  id: number
  position: number
  heading: string | null
  markdown: string
  status: Status
  duplicateOf: number | null
}

export interface PageDetail extends PageSummary {
  finalUrl: string
  sections: Section[]
}

export interface JobEvent {
  id: number
  url: string
  kind: EventKind
  reason: string
}

export interface Job {
  id: number
  startUrl: string
  maxPages: number
  maxDepth: number
  status: JobStatus
  message: string
  events: JobEvent[]
}

export interface PageFilters {
  status: Status | 'all'
  search: string
  duplicatesOnly: boolean
  jobId: number | null
  offset: number
}

export interface PageList {
  pages: PageSummary[]
  hasMore: boolean
}

export class ApiError extends Error {
  readonly status: number

  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

// --- requests ---------------------------------------------------------------------------------

const BASE = '/picker/api'
const TOKEN_HEADER = 'X-Picker-Token'

// The token is new each time the server starts. Fetched once, and again if the server says no
// (it was restarted while this page stayed open).
let token: Promise<string> | null = null

function loadToken(): Promise<string> {
  if (token === null) {
    const pending = getJson('/session').then((body) => reader(body, 'session').str('token'))
    pending.catch(() => {
      // A failed fetch must not be remembered, or every later click would fail the same way.
      if (token === pending) token = null
    })
    token = pending
  }
  return token
}

async function getJson(path: string): Promise<unknown> {
  return readReply(await fetch(BASE + path))
}

async function postJson(path: string, body: unknown, retry = true): Promise<unknown> {
  const response = await fetch(BASE + path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', [TOKEN_HEADER]: await loadToken() },
    body: JSON.stringify(body),
  })
  if (response.status === 403 && retry) {
    token = null
    return postJson(path, body, false)
  }
  return readReply(response)
}

async function readReply(response: Response): Promise<unknown> {
  if (response.ok) return response.json()
  throw new ApiError(await errorText(response), response.status)
}

async function errorText(response: Response): Promise<string> {
  try {
    const body: unknown = await response.json()
    const detail = isRecord(body) ? body.detail : undefined
    if (typeof detail === 'string') return detail
    if (response.status === 422) return 'Check the form: one of the values is not allowed.'
  } catch {
    // Not JSON. Fall through to the status line.
  }
  return `The picker answered ${response.status}. Is \`rag picker\` still running?`
}

// --- calls --------------------------------------------------------------------------------------

export async function getCounts(): Promise<Counts> {
  const body = reader(await getJson('/counts'), 'counts')
  return {
    staged: body.num('staged'),
    approved: body.num('approved'),
    rejected: body.num('rejected'),
  }
}

export async function startCrawl(url: string, maxPages: number, maxDepth: number): Promise<number> {
  const body = await postJson('/jobs', { url, max_pages: maxPages, max_depth: maxDepth })
  return reader(body, 'job start').num('id')
}

export async function getJob(id: number): Promise<Job> {
  return parseJob(await getJson(`/jobs/${id}`))
}

export async function getRecentJobs(): Promise<Job[]> {
  const body = await getJson('/jobs')
  if (!Array.isArray(body)) throw new Error('Bad reply for jobs')
  return body.map(parseJob)
}

export async function getPages(filters: PageFilters): Promise<PageList> {
  const query = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(filters.offset) })
  if (filters.status !== 'all') query.set('status', filters.status)
  if (filters.search.trim()) query.set('search', filters.search.trim())
  if (filters.duplicatesOnly) query.set('duplicates_only', 'true')
  if (filters.jobId !== null) query.set('job', String(filters.jobId))
  const body = reader(await getJson(`/pages?${query}`), 'page list')
  return { pages: body.list('pages').map(parsePageSummary), hasMore: body.bool('has_more') }
}

export async function getPage(id: number): Promise<PageDetail> {
  const body = reader(await getJson(`/pages/${id}`), 'page')
  return {
    ...parsePageSummary(body.raw),
    finalUrl: body.str('final_url'),
    sections: body.list('sections').map(parseSection),
  }
}

export function originalUrl(pageId: number): string {
  return `${BASE}/pages/${pageId}/original`
}

/** Set pages and every section on them. */
export async function setPageStatus(ids: number[], status: Status): Promise<void> {
  await postJson('/pages/status', { ids, status })
}

/** Set only these sections. The page's own status stays as it was. */
export async function setSectionStatus(ids: number[], status: Status): Promise<void> {
  await postJson('/sections/status', { ids, status })
}

// --- checking replies -------------------------------------------------------------------------

function parseJob(value: unknown): Job {
  const body = reader(value, 'job')
  return {
    id: body.num('id'),
    startUrl: body.str('start_url'),
    maxPages: body.num('max_pages'),
    maxDepth: body.num('max_depth'),
    status: body.oneOf('status', ['running', 'done', 'blocked', 'failed']),
    message: body.str('message'),
    events: body.has('events') ? body.list('events').map(parseEvent) : [],
  }
}

function parseEvent(value: unknown): JobEvent {
  const body = reader(value, 'job event')
  return {
    id: body.num('id'),
    url: body.str('url'),
    kind: body.oneOf('kind', ['fetched', 'skipped', 'blocked']),
    reason: body.str('reason'),
  }
}

function parsePageSummary(value: unknown): PageSummary {
  const body = reader(value, 'page')
  return {
    id: body.num('id'),
    url: body.str('url'),
    title: body.str('title'),
    status: body.oneOf('status', ['staged', 'approved', 'rejected']),
    fetchedAt: body.str('fetched_at'),
    jobId: body.numOrNull('job_id'),
    duplicateOf: body.numOrNull('duplicate_of'),
    nearDuplicateOf: body.numOrNull('near_duplicate_of'),
    nearDuplicateScore: body.numOrNull('near_duplicate_score'),
  }
}

function parseSection(value: unknown): Section {
  const body = reader(value, 'section')
  return {
    id: body.num('id'),
    position: body.num('position'),
    heading: body.strOrNull('heading'),
    markdown: body.str('markdown'),
    status: body.oneOf('status', ['staged', 'approved', 'rejected']),
    duplicateOf: body.numOrNull('duplicate_of'),
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

/** Reads fields off an unknown JSON object, throwing a clear message when one is the wrong type. */
class Fields {
  constructor(
    readonly raw: Record<string, unknown>,
    private readonly what: string,
  ) {}

  private bad(key: string): Error {
    return new Error(`Bad reply for ${this.what}: "${key}" is missing or the wrong type`)
  }

  has(key: string): boolean {
    return key in this.raw
  }

  str(key: string): string {
    const value = this.raw[key]
    if (typeof value !== 'string') throw this.bad(key)
    return value
  }

  strOrNull(key: string): string | null {
    const value = this.raw[key]
    if (value === null) return null
    return this.str(key)
  }

  num(key: string): number {
    const value = this.raw[key]
    if (typeof value !== 'number') throw this.bad(key)
    return value
  }

  numOrNull(key: string): number | null {
    const value = this.raw[key]
    if (value === null) return null
    return this.num(key)
  }

  bool(key: string): boolean {
    const value = this.raw[key]
    if (typeof value !== 'boolean') throw this.bad(key)
    return value
  }

  list(key: string): unknown[] {
    const value = this.raw[key]
    if (!Array.isArray(value)) throw this.bad(key)
    return value
  }

  oneOf<T extends string>(key: string, allowed: readonly T[]): T {
    const value = this.raw[key]
    const match = allowed.find((option) => option === value)
    if (match === undefined) throw this.bad(key)
    return match
  }
}

function reader(value: unknown, what: string): Fields {
  if (!isRecord(value)) throw new Error(`Bad reply for ${what}`)
  return new Fields(value, what)
}
