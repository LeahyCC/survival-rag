import { useCallback, useEffect, useRef, useState } from 'react'

import Markdown, { type Components } from 'react-markdown'

import {
  getPage,
  isTagged,
  originalUrl,
  type PageDetail,
  type PageTags,
  type Section,
  setPageStatus,
  setPageTags,
  setSectionStatus,
  UNAPPROVED_NOTICE,
  UNKNOWN_LICENSE,
} from './api'
import { ConfirmUnknownLicense } from './ConfirmUnknownLicense'
import { pagesHash } from './route'
import { TagsEditor } from './TagsEditor'
import { useVocab } from './useVocab'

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

// Said next to the disabled approve boxes, so a person knows what to do and not only that they cannot.
const NEEDS_TAGS = 'To approve, choose at least one topic and a license, then save the tags.'

function hostOf(address: string): string {
  try {
    return new URL(address).hostname
  } catch {
    return address
  }
}

function tagsOf(page: PageDetail): PageTags {
  return { topics: page.topics, license: page.license, safetyTags: page.safetyTags }
}

export function Preview({ pageId }: { pageId: number }) {
  const [page, setPage] = useState<PageDetail | null>(null)
  const [error, setError] = useState<string | null>(null)
  const pageBox = useRef<HTMLInputElement>(null)
  const { vocab, error: vocabError } = useVocab()
  // What is being edited in the tag form. null until the page loads, and again after a save so the
  // form shows what the server kept. Not reset by a tick, or a half-made choice would be lost.
  const [draft, setDraft] = useState<PageTags | null>(null)
  const [savingTags, setSavingTags] = useState(false)
  // Set when saving tags sent the page back to staged, so the person is told why the ticks went.
  const [notice, setNotice] = useState<string | null>(null)
  // An approval waiting for a yes, because the license is unknown. It gets `true` once confirmed.
  const [askFirst, setAskFirst] = useState<((confirmed: boolean) => void) | null>(null)

  // Every read gets a number, and only the newest may update the screen: a slow reply from an
  // earlier click must not undo a later one.
  const newest = useRef(0)
  const load = useCallback(() => {
    const mine = ++newest.current
    getPage(pageId)
      .then((detail) => {
        if (mine !== newest.current) return
        setPage(detail)
        setDraft((editing) => editing ?? tagsOf(detail))
        setError(null)
      })
      .catch((e: unknown) => {
        if (mine === newest.current) setError(errorText(e))
      })
  }, [pageId])

  useEffect(() => {
    setPage(null)
    setDraft(null)
    setNotice(null)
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

  async function saveTags(id: number, tags: PageTags) {
    setSavingTags(true)
    try {
      const moved = await setPageTags([id], tags)
      setNotice(moved.length > 0 ? UNAPPROVED_NOTICE : null)
      setError(null)
      setDraft(null) // the read below fills it with what the server kept
    } catch (e) {
      setError(errorText(e))
    } finally {
      setSavingTags(false)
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
  const tagged = isTagged(page) // the saved tags, which are what the server checks
  const unknownLicense = page.license === UNKNOWN_LICENSE
  const dirty = draft !== null && JSON.stringify(draft) !== JSON.stringify(tagsOf(page))

  // Approving goes through here: an unknown license asks first, anything else just runs.
  function approving(run: (confirmed: boolean) => void) {
    if (unknownLicense) setAskFirst(() => run)
    else run(false)
  }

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
            disabled={!tagged && ticks !== 'all'} // unticking stays possible: older approvals may have no tags
            aria-describedby={tagged ? undefined : 'needs-tags'}
            onChange={(e) => {
              const next = e.target.checked ? 'approved' : 'staged'
              const run = (confirmed: boolean) =>
                void change(
                  (before) => ({
                    ...before,
                    status: next,
                    sections: before.sections.map((section) => ({ ...section, status: next })),
                  }),
                  () => setPageStatus([page.id], next, confirmed),
                )
              if (next === 'approved') approving(run)
              else run(false)
            }}
          />{' '}
          Approve the whole page
        </label>
        <span className={`status ${page.status}`}>{page.status}</span>
        <span className="hint">
          {approvedCount} of {page.sections.length} sections approved
        </span>
        {!tagged && (
          <span
            id="needs-tags"
            className="hint"
          >
            {NEEDS_TAGS}
          </span>
        )}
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

      <section
        className="tags-panel"
        aria-labelledby="tags-title"
      >
        <h3 id="tags-title">Tags</h3>
        {unknownLicense && (
          <p className="license-warning">
            License unknown: we may not be allowed to keep this text. Check the site&apos;s terms
            first.
          </p>
        )}
        {notice && (
          <p
            className="flag"
            role="status"
          >
            {notice}
          </p>
        )}
        {page.tagsFromPreset && (
          <p className="flag">
            These tags were filled in from the preset for {hostOf(page.url)}. Check them, then save.
          </p>
        )}
        {vocabError && (
          <p
            className="error"
            role="alert"
          >
            {vocabError}
          </p>
        )}
        {vocab && draft && (
          <>
            <TagsEditor
              vocab={vocab}
              value={draft}
              onChange={setDraft}
            />
            <div className="tag-actions">
              <button
                type="button"
                className="primary"
                disabled={savingTags}
                onClick={() => void saveTags(page.id, draft)}
              >
                Save tags
              </button>
              {dirty && <span className="hint">Not saved yet.</span>}
            </div>
          </>
        )}
      </section>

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
                    disabled={!tagged && section.status !== 'approved'}
                    aria-describedby={tagged ? undefined : 'needs-tags'}
                    onChange={(e) => {
                      const next = e.target.checked ? 'approved' : 'staged'
                      const run = (confirmed: boolean) =>
                        void change(
                          (before) => ({
                            ...before,
                            sections: before.sections.map((other) =>
                              other.id === section.id ? { ...other, status: next } : other,
                            ),
                          }),
                          () => setSectionStatus([section.id], next, confirmed),
                        )
                      if (next === 'approved') approving(run)
                      else run(false)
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

      {askFirst && (
        <ConfirmUnknownLicense
          count={1}
          onCancel={() => setAskFirst(null)}
          onConfirm={() => {
            askFirst(true)
            setAskFirst(null)
          }}
        />
      )}
    </section>
  )
}
