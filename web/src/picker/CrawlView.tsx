import { type FormEvent, useEffect, useState } from 'react'

import {
  DEFAULT_MAX_DEPTH,
  DEFAULT_MAX_PAGES,
  getJob,
  getRecentJobs,
  type Job,
  MAX_DEPTH_LIMIT,
  MAX_PAGES_LIMIT,
  startCrawl,
} from './api'
import { pagesHash } from './route'

// How often to ask the server how the crawl is going. The crawler itself waits 1 to 2 seconds
// between requests, so asking faster would only repeat the answer.
const POLL_MS = 2000

const KIND_LABEL = { fetched: 'Fetched', skipped: 'Skipped', blocked: 'Blocked' } as const
const STATUS_LABEL = {
  running: 'Running',
  done: 'Done',
  blocked: 'Stopped by the site',
  failed: 'Failed',
} as const

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

export function CrawlView() {
  const [url, setUrl] = useState('')
  const [maxPages, setMaxPages] = useState(String(DEFAULT_MAX_PAGES))
  const [maxDepth, setMaxDepth] = useState(String(DEFAULT_MAX_DEPTH))
  const [jobId, setJobId] = useState<number | null>(null)
  const [job, setJob] = useState<Job | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [starting, setStarting] = useState(false)

  // Open on the newest crawl, so a reload during a long crawl picks up where it was.
  useEffect(() => {
    let current = true
    getRecentJobs()
      .then((jobs) => {
        if (current && jobs[0]) setJobId(jobs[0].id)
      })
      .catch((e: unknown) => current && setError(errorText(e)))
    return () => {
      current = false
    }
  }, [])

  // Ask again every few seconds, but only while the crawl is running.
  useEffect(() => {
    if (jobId === null) return
    let current = true
    let timer: number | undefined
    const poll = () => {
      getJob(jobId)
        .then((latest) => {
          if (!current) return
          setJob(latest)
          if (latest.status === 'running') timer = window.setTimeout(poll, POLL_MS)
        })
        .catch((e: unknown) => {
          if (!current) return
          setError(errorText(e))
          timer = window.setTimeout(poll, POLL_MS) // the server may be restarting: keep trying
        })
    }
    poll()
    return () => {
      current = false
      window.clearTimeout(timer)
    }
  }, [jobId])

  async function onSubmit(event: FormEvent) {
    event.preventDefault()
    setError(null)
    setStarting(true)
    try {
      const id = await startCrawl(url.trim(), Number(maxPages), Number(maxDepth))
      setJob(null)
      setJobId(id)
    } catch (e) {
      setError(errorText(e))
    } finally {
      setStarting(false)
    }
  }

  const running = job?.status === 'running'
  const blocked = job?.events.filter((event) => event.kind === 'blocked') ?? []
  const fetchedCount = job?.events.filter((event) => event.kind === 'fetched').length ?? 0
  const skippedCount = job?.events.filter((event) => event.kind === 'skipped').length ?? 0

  return (
    <section aria-labelledby="crawl-title">
      <h2 id="crawl-title">Crawl a site</h2>
      <form
        className="crawl-form"
        onSubmit={onSubmit}
      >
        <label className="field wide">
          Web address
          <input
            type="url"
            required
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://www.ready.gov/drought"
          />
        </label>
        <label className="field">
          Page limit
          <input
            type="number"
            min={1}
            max={MAX_PAGES_LIMIT}
            required
            value={maxPages}
            onChange={(e) => setMaxPages(e.target.value)}
          />
        </label>
        <label className="field">
          Depth limit
          <input
            type="number"
            min={0}
            max={MAX_DEPTH_LIMIT}
            required
            value={maxDepth}
            onChange={(e) => setMaxDepth(e.target.value)}
          />
        </label>
        <button
          type="submit"
          className="primary"
          disabled={starting || running}
        >
          {running ? 'Crawl running' : 'Start crawl'}
        </button>
      </form>
      <p className="hint">
        Stays on one site, obeys robots.txt and waits 1 to 2 seconds between pages. Depth 0 is the
        start page only.
      </p>

      {error && (
        <p
          className="error"
          role="alert"
        >
          {error}
        </p>
      )}

      {job && (
        <div
          className="job"
          aria-live="polite"
        >
          <h3>
            Crawl {job.id}: {STATUS_LABEL[job.status]}
          </h3>
          <p className="hint">
            {job.startUrl}. {fetchedCount} fetched, {skippedCount} skipped, {blocked.length}{' '}
            blocked.
          </p>
          {job.status === 'failed' && <p className="error">{job.message}</p>}

          {blocked.length > 0 && (
            <div
              className="block-warning"
              role="alert"
            >
              <strong>The site told us to stop.</strong> The crawl ended. Do not retry now: wait, or
              pick a page that is allowed.
              <ul>
                {blocked.map((event) => (
                  <li key={event.id}>
                    {event.url}: {event.reason}
                  </li>
                ))}
              </ul>
            </div>
          )}

          {job.status !== 'running' && fetchedCount > 0 && (
            <p>
              <a href={pagesHash(job.id)}>
                Review the {fetchedCount} {fetchedCount === 1 ? 'page' : 'pages'} from this crawl
              </a>
            </p>
          )}

          {job.events.length > 0 && (
            <ul className="events">
              {job.events.map((event) => (
                <li
                  key={event.id}
                  className={`event ${event.kind}`}
                >
                  <span className="event-kind">{KIND_LABEL[event.kind]}</span> {event.url}
                  {event.reason && <span className="event-reason"> ({event.reason})</span>}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  )
}
