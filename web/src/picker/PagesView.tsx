import { type FormEvent, useCallback, useEffect, useRef, useState } from 'react'

import {
  ApprovalRefused,
  type Choice,
  type Counts,
  getCounts,
  getPages,
  PAGE_SIZE,
  type PageSummary,
  type PageTags,
  setPageStatus,
  setPageTags,
  type Status,
  UNAPPROVED_NOTICE,
  UNKNOWN_LICENSE,
} from './api'
import { ConfirmUnknownLicense } from './ConfirmUnknownLicense'
import { previewHash } from './route'
import { TagsEditor } from './TagsEditor'
import { useVocab } from './useVocab'

const STATUS_FILTERS: { value: Status | 'all'; label: string }[] = [
  { value: 'all', label: 'All' },
  { value: 'staged', label: 'Staged' },
  { value: 'approved', label: 'Approved' },
  { value: 'rejected', label: 'Rejected' },
]

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

const NO_TAGS: PageTags = { topics: [], license: null, safetyTags: [] }

function labelOf(choices: Choice[] | undefined, id: string): string {
  return choices?.find((choice) => choice.id === id)?.label ?? id
}

/** A refused approval, with the titles of the pages that need work so the person can go and fix them. */
interface Refusal {
  message: string
  pages: { id: number; title: string }[]
}

/** What to show in the duplicate column: an exact copy, a near copy with its overlap, or nothing. */
function duplicateLabel(page: PageSummary): string {
  if (page.duplicateOf !== null) return `Same text as #${page.duplicateOf}`
  if (page.nearDuplicateOf !== null) {
    const score = page.nearDuplicateScore === null ? '' : ` (${page.nearDuplicateScore.toFixed(2)})`
    return `Near copy of #${page.nearDuplicateOf}${score}`
  }
  return ''
}

export function PagesView({ jobId }: { jobId: number | null }) {
  const [status, setStatus] = useState<Status | 'all'>('all')
  const [searchBox, setSearchBox] = useState('')
  const [search, setSearch] = useState('')
  const [duplicatesOnly, setDuplicatesOnly] = useState(false)
  const [topic, setTopic] = useState('')
  const [license, setLicense] = useState('')
  const [untaggedOnly, setUntaggedOnly] = useState(false)
  const [offset, setOffset] = useState(0)
  const [pages, setPages] = useState<PageSummary[]>([])
  const [hasMore, setHasMore] = useState(false)
  const [counts, setCounts] = useState<Counts | null>(null)
  const [selected, setSelected] = useState<ReadonlySet<number>>(new Set())
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const selectAll = useRef<HTMLInputElement>(null)
  const { vocab, error: vocabError } = useVocab()
  const [refusal, setRefusal] = useState<Refusal | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  // The tag form for "Tag ticked pages". null while it is closed.
  const [tagDraft, setTagDraft] = useState<PageTags | null>(null)
  // Waiting for a yes before approving pages whose license is unknown. Holds how many there are.
  const [askFirst, setAskFirst] = useState<number | null>(null)

  // Read the rows again whenever a filter changes. Every read gets a number and only the newest may
  // update the screen, or a slow answer could overwrite the list the person is looking at.
  const newest = useRef(0)
  const load = useCallback(() => {
    const mine = ++newest.current
    Promise.all([
      getPages({ status, search, duplicatesOnly, topic, license, untaggedOnly, jobId, offset }),
      getCounts(),
    ])
      .then(([list, latestCounts]) => {
        if (mine !== newest.current) return
        setPages(list.pages)
        setHasMore(list.hasMore)
        setCounts(latestCounts)
        setError(null)
      })
      .catch((e: unknown) => {
        if (mine === newest.current) setError(errorText(e))
      })
  }, [status, search, duplicatesOnly, topic, license, untaggedOnly, jobId, offset])

  useEffect(() => {
    setSelected(new Set()) // ticks belong to the rows that were on screen
    load()
    return () => {
      newest.current++
    }
  }, [load])

  const allTicked = pages.length > 0 && pages.every((page) => selected.has(page.id))
  const someTicked = selected.size > 0 && !allTicked
  useEffect(() => {
    if (selectAll.current) selectAll.current.indeterminate = someTicked
  }, [someTicked])

  function changeFilter(change: () => void) {
    change()
    setOffset(0)
  }

  function onSearch(event: FormEvent) {
    event.preventDefault()
    changeFilter(() => setSearch(searchBox))
  }

  function toggle(id: number, ticked: boolean) {
    setSelected((before) => {
      const next = new Set(before)
      if (ticked) next.add(id)
      else next.delete(id)
      return next
    })
  }

  async function apply(next: Status, confirmUnknownLicense = false) {
    setBusy(true)
    setRefusal(null)
    setNotice(null)
    try {
      await setPageStatus([...selected], next, confirmUnknownLicense)
      setError(null)
      setSelected(new Set())
      load()
    } catch (e) {
      if (e instanceof ApprovalRefused) {
        // All or nothing: none were approved. Say which pages hold it up.
        const ids = e.reason === 'untagged' ? e.untaggedPageIds : e.unknownLicensePageIds
        setError(null)
        setRefusal({
          message: e.message,
          pages: ids.map((id) => ({
            id,
            title: pages.find((p) => p.id === id)?.title ?? `Page ${id}`,
          })),
        })
      } else {
        setError(errorText(e))
      }
    } finally {
      setBusy(false)
    }
  }

  // Approving asks first when any ticked page has an unknown license. The list knows each row's
  // license, so the question comes before the request and not after a refusal.
  function approve() {
    const unknown = pages.filter((p) => selected.has(p.id) && p.license === UNKNOWN_LICENSE).length
    if (unknown > 0) setAskFirst(unknown)
    else void apply('approved')
  }

  async function applyTags(tags: PageTags) {
    setBusy(true)
    setRefusal(null)
    try {
      const moved = await setPageTags([...selected], tags)
      setNotice(moved.length > 0 ? UNAPPROVED_NOTICE : null)
      setError(null)
      setTagDraft(null) // the ticks stay, so the next click can approve the pages just tagged
      load()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  const none = selected.size === 0 || busy

  return (
    <section aria-labelledby="pages-title">
      <h2 id="pages-title">Pages</h2>

      {counts && (
        <p
          className="counts"
          aria-label="Pages by status"
        >
          <span>Staged {counts.staged}</span>
          <span>Approved {counts.approved}</span>
          <span>Rejected {counts.rejected}</span>
        </p>
      )}

      {jobId !== null && (
        <p className="hint">
          Only pages from crawl {jobId}. <a href="#/pages">Show all pages</a>
        </p>
      )}

      <div className="toolbar">
        <form
          role="search"
          onSubmit={onSearch}
        >
          <label className="field">
            Search
            <input
              type="search"
              value={searchBox}
              onChange={(e) => setSearchBox(e.target.value)}
              placeholder="Title, address or text"
            />
          </label>
          <button type="submit">Search</button>
        </form>
        <label className="field">
          Status
          <select
            value={status}
            onChange={(e) => {
              const picked = STATUS_FILTERS.find((option) => option.value === e.target.value)
              if (picked) changeFilter(() => setStatus(picked.value))
            }}
          >
            {STATUS_FILTERS.map((option) => (
              <option
                key={option.value}
                value={option.value}
              >
                {option.label}
              </option>
            ))}
          </select>
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={duplicatesOnly}
            onChange={(e) => changeFilter(() => setDuplicatesOnly(e.target.checked))}
          />{' '}
          Duplicates only
        </label>
        <label className="field">
          Topic
          <select
            value={topic}
            onChange={(e) => changeFilter(() => setTopic(e.target.value))}
          >
            <option value="">Any topic</option>
            {vocab?.topics.map((choice) => (
              <option
                key={choice.id}
                value={choice.id}
              >
                {choice.label}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          License
          <select
            value={license}
            onChange={(e) => changeFilter(() => setLicense(e.target.value))}
          >
            <option value="">Any license</option>
            {vocab?.licenses.map((choice) => (
              <option
                key={choice.id}
                value={choice.id}
              >
                {choice.label}
              </option>
            ))}
          </select>
        </label>
        <label className="check">
          <input
            type="checkbox"
            checked={untaggedOnly}
            onChange={(e) => changeFilter(() => setUntaggedOnly(e.target.checked))}
          />{' '}
          Untagged only
        </label>
      </div>

      <div
        className="bulk"
        role="group"
        aria-label="Change the ticked pages"
      >
        <span>{selected.size} ticked</span>
        <button
          type="button"
          className="primary"
          disabled={none}
          onClick={approve}
        >
          Approve
        </button>
        <button
          type="button"
          disabled={none}
          onClick={() => void apply('rejected')}
        >
          Reject
        </button>
        <button
          type="button"
          disabled={none}
          onClick={() => void apply('staged')}
        >
          Back to staged
        </button>
        <button
          type="button"
          disabled={none || vocab === null}
          aria-expanded={tagDraft !== null}
          onClick={() => setTagDraft(tagDraft === null ? NO_TAGS : null)}
        >
          Tag ticked pages
        </button>
      </div>

      {tagDraft !== null && vocab && (
        <section
          className="tags-panel"
          aria-label="Tag the ticked pages"
        >
          <p className="hint">
            These tags replace the tags on the {selected.size} ticked{' '}
            {selected.size === 1 ? 'page' : 'pages'}.
          </p>
          <TagsEditor
            vocab={vocab}
            value={tagDraft}
            onChange={setTagDraft}
          />
          <div className="tag-actions">
            <button
              type="button"
              className="primary"
              disabled={none}
              onClick={() => void applyTags(tagDraft)}
            >
              Apply to {selected.size} {selected.size === 1 ? 'page' : 'pages'}
            </button>
            <button
              type="button"
              onClick={() => setTagDraft(null)}
            >
              Cancel
            </button>
          </div>
        </section>
      )}

      {vocabError && (
        <p
          className="error"
          role="alert"
        >
          {vocabError}
        </p>
      )}

      {error && (
        <p
          className="error"
          role="alert"
        >
          {error}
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

      {refusal && (
        <div
          className="refusal"
          role="alert"
        >
          <p>{refusal.message} Nothing was approved.</p>
          <ul>
            {refusal.pages.map((page) => (
              <li key={page.id}>
                <a href={previewHash(page.id)}>{page.title}</a> (#{page.id})
              </li>
            ))}
          </ul>
        </div>
      )}

      {pages.length === 0 && !error ? (
        <p className="hint">No pages match. Crawl a site, or loosen the filters.</p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th scope="col">
                  <input
                    ref={selectAll}
                    type="checkbox"
                    aria-label="Tick all pages in this list"
                    checked={allTicked}
                    onChange={(e) =>
                      setSelected(e.target.checked ? new Set(pages.map((p) => p.id)) : new Set())
                    }
                  />
                </th>
                <th scope="col">Title</th>
                <th scope="col">Address</th>
                <th scope="col">Status</th>
                <th scope="col">Topics</th>
                <th scope="col">License</th>
                <th scope="col">Duplicate</th>
              </tr>
            </thead>
            <tbody>
              {pages.map((page) => (
                <tr key={page.id}>
                  <td>
                    <input
                      type="checkbox"
                      aria-label={`Tick ${page.title}`}
                      checked={selected.has(page.id)}
                      onChange={(e) => toggle(page.id, e.target.checked)}
                    />
                  </td>
                  <td>
                    <a href={previewHash(page.id)}>{page.title}</a>
                  </td>
                  <td className="url">{page.url}</td>
                  <td>
                    <span className={`status ${page.status}`}>{page.status}</span>
                  </td>
                  <td>
                    {page.topics.length === 0 ? (
                      <span className="hint">None</span>
                    ) : (
                      page.topics.map((id) => labelOf(vocab?.topics, id)).join(', ')
                    )}
                  </td>
                  <td>
                    {page.license === null && <span className="hint">Not set</span>}
                    {page.license === UNKNOWN_LICENSE && (
                      <span className="badge warn">{labelOf(vocab?.licenses, page.license)}</span>
                    )}
                    {page.license !== null &&
                      page.license !== UNKNOWN_LICENSE &&
                      labelOf(vocab?.licenses, page.license)}
                    {page.tagsFromPreset && <span className="hint"> (preset)</span>}
                  </td>
                  <td className="dup">{duplicateLabel(page)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="pager">
        <button
          type="button"
          disabled={offset === 0}
          onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
        >
          Previous
        </button>
        <span>
          {pages.length === 0 ? 0 : offset + 1} to {offset + pages.length}
        </span>
        <button
          type="button"
          disabled={!hasMore}
          onClick={() => setOffset(offset + PAGE_SIZE)}
        >
          Next
        </button>
      </div>

      {askFirst !== null && (
        <ConfirmUnknownLicense
          count={askFirst}
          onCancel={() => setAskFirst(null)}
          onConfirm={() => {
            setAskFirst(null)
            void apply('approved', true)
          }}
        />
      )}
    </section>
  )
}
