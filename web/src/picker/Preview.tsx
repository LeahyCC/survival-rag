import { useCallback, useEffect, useRef, useState } from 'react'

import Markdown, { type Components } from 'react-markdown'

import {
  getPage,
  originalUrl,
  type PageDetail,
  type Section,
  setPageStatus,
  setSectionStatus,
} from './api'
import { pagesHash } from './route'

// The cleaned text came from a web page, so it is untrusted. react-markdown turns it into React
// elements (never raw HTML) and drops unsafe link types. On top of that: links open in a new tab
// with no referrer, and pictures are not drawn at all, so viewing a page never makes a request.
const markdownComponents: Components = {
  a: ({ node: _node, ...props }) => (
    <a
      {...props}
      target="_blank"
      rel="noreferrer noopener"
    />
  ),
  img: () => null,
}

type TickState = 'none' | 'some' | 'all'

function tickState(sections: Section[], pageStatus: string): TickState {
  // A page with no sections has nothing to tick one by one, so its own status stands in.
  if (sections.length === 0) return pageStatus === 'approved' ? 'all' : 'none'
  const approved = sections.filter((section) => section.status === 'approved').length
  if (approved === 0) return 'none'
  return approved === sections.length ? 'all' : 'some'
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

export function Preview({ pageId }: { pageId: number }) {
  const [page, setPage] = useState<PageDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const pageBox = useRef<HTMLInputElement>(null)

  // Every read gets a number, and only the newest may update the screen: a slow reply from an
  // earlier click must not undo a later one.
  const newest = useRef(0)
  const load = useCallback(() => {
    const mine = ++newest.current
    getPage(pageId)
      .then((detail) => {
        if (mine !== newest.current) return
        setPage(detail)
        setError(null)
      })
      .catch((e: unknown) => {
        if (mine === newest.current) setError(errorText(e))
      })
  }, [pageId])

  useEffect(() => {
    setPage(null)
    load()
    return () => {
      newest.current++ // leaving this page: drop any reply still on its way
    }
  }, [load])

  const ticks = page ? tickState(page.sections, page.status) : 'none'
  useEffect(() => {
    if (pageBox.current) pageBox.current.indeterminate = ticks === 'some'
  }, [ticks])

  // Show the tick at once, then tell the server and read the truth back. If the server says no, the
  // read puts the box back where it really is. The box is never disabled while waiting: that would
  // throw the keyboard focus out of it.
  async function change(optimistic: (before: PageDetail) => PageDetail, save: () => Promise<void>) {
    setPage((before) => (before ? optimistic(before) : before))
    try {
      await save()
    } catch (e) {
      setError(errorText(e))
    }
    load()
  }

  if (error && !page) {
    return (
      <p
        className="error"
        role="alert"
      >
        {error} <a href={pagesHash(null)}>Back to pages</a>
      </p>
    )
  }
  if (!page) return <p className="hint">Loading the page...</p>

  const approvedCount = page.sections.filter((section) => section.status === 'approved').length

  return (
    <section aria-labelledby="preview-title">
      <p>
        <a href={pagesHash(page.jobId)}>Back to pages</a>
      </p>
      <h2 id="preview-title">{page.title}</h2>
      <p className="url">{page.finalUrl}</p>

      {error && (
        <p
          className="error"
          role="alert"
        >
          {error}
        </p>
      )}

      <div className="preview-bar">
        <label className="check">
          <input
            ref={pageBox}
            type="checkbox"
            checked={ticks === 'all'}
            onChange={(e) => {
              const next = e.target.checked ? 'approved' : 'staged'
              void change(
                (before) => ({
                  ...before,
                  status: next,
                  sections: before.sections.map((section) => ({ ...section, status: next })),
                }),
                () => setPageStatus([page.id], next),
              )
            }}
          />{' '}
          Approve the whole page
        </label>
        <span className={`status ${page.status}`}>{page.status}</span>
        <span className="hint">
          {approvedCount} of {page.sections.length} sections approved
        </span>
      </div>
      {page.duplicateOf !== null && (
        <p className="flag">This page has the same text as page #{page.duplicateOf}.</p>
      )}
      {page.nearDuplicateOf !== null && (
        <p className="flag">
          This page is a near copy of page #{page.nearDuplicateOf}
          {page.nearDuplicateScore !== null && ` (${page.nearDuplicateScore.toFixed(2)} overlap)`}.
        </p>
      )}

      <div className="preview-grid">
        <div className="cleaned">
          <h3>Cleaned text</h3>
          {page.sections.length === 0 && <p className="hint">This page has no text.</p>}
          {page.sections.map((section) => (
            <article
              key={section.id}
              className="section"
            >
              <div className="section-bar">
                <label className="check">
                  <input
                    type="checkbox"
                    checked={section.status === 'approved'}
                    onChange={(e) => {
                      const next = e.target.checked ? 'approved' : 'staged'
                      void change(
                        (before) => ({
                          ...before,
                          sections: before.sections.map((other) =>
                            other.id === section.id ? { ...other, status: next } : other,
                          ),
                        }),
                        () => setSectionStatus([section.id], next),
                      )
                    }}
                  />{' '}
                  Approve {section.heading ?? 'the intro'}
                </label>
                {section.status === 'rejected' && <span className="status rejected">rejected</span>}
                {section.duplicateOf !== null && (
                  <span className="flag">Same text as section #{section.duplicateOf}</span>
                )}
              </div>
              <div className="markdown">
                <Markdown components={markdownComponents}>{section.markdown}</Markdown>
              </div>
            </article>
          ))}
        </div>

        <div className="original">
          <h3>Original page</h3>
          {/* The address is our stored copy, never the live site.
              Why not an empty sandbox attribute: in the Chromium browser we tested (2026-12-01), the
              request from a frame with an opaque origin to our localhost address was refused before it
              was sent (net::ERR_BLOCKED_BY_CLIENT), so the frame stayed blank. Other browsers may
              allow it, but this form works in all of them and is just as sealed.
              Why this is still safe: the response carries a Content-Security-Policy "sandbox"
              header with no flags (server.py, original_csp), which re-seals the loaded document as
              opaque and script-free. With no scripts able to run, the same-origin flag grants
              nothing.
              NEVER add the scripts flag next to it (the sandbox flag named allow- plus "scripts"):
              scripts plus same-origin lets the frame remove its own sandbox. */}
          <iframe
            title="The original page, as stored"
            sandbox="allow-same-origin"
            src={originalUrl(page.id)}
          />
        </div>
      </div>
    </section>
  )
}
