import { useEffect, useId, useState } from 'react'

import { type ExportItem, type ExportMode, type ExportReport, getCorpusDir, runExport } from './api'

// A report can list thousands of files. Past this many rows a group says how many more there are, so
// the page stays quick to scroll. The full list is what the command line prints.
const MAX_ROWS = 200

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

function Group({ title, items }: { title: string; items: ExportItem[] }) {
  if (items.length === 0) return null
  return (
    <div className="export-group">
      <h4>
        {title} ({items.length})
      </h4>
      <ul className="events">
        {items.slice(0, MAX_ROWS).map((item) => (
          <li
            key={item.path}
            className="event"
          >
            {item.path} <span className="event-reason">({item.reason})</span>
          </li>
        ))}
        {items.length > MAX_ROWS && <li className="hint">and {items.length - MAX_ROWS} more</li>}
      </ul>
    </div>
  )
}

/** Paths and reasons are shown as text only. A file's contents never reach this page. */
function Report({ report }: { report: ExportReport }) {
  const preview = report.dryRun
  const nothing =
    report.written.length +
      report.removed.length +
      report.kept.length +
      report.skipped.length +
      report.unchanged.length ===
    0
  return (
    <div
      className="job"
      aria-live="polite"
    >
      <h3>{preview ? 'Preview: nothing has been changed yet' : 'Export finished'}</h3>
      <p className="hint">
        {report.written.length} {preview ? 'to write' : 'written'}, {report.removed.length}{' '}
        {preview ? 'to remove' : 'removed'}, {report.unchanged.length} unchanged,{' '}
        {report.kept.length} kept, {report.skipped.length} skipped.
      </p>
      {nothing && <p>Nothing is approved, so there is nothing to export.</p>}
      {report.kept.length > 0 && (
        <p className="refusal">
          Kept files were edited by hand. The picker leaves them as they are and says so each time.
        </p>
      )}
      <Group
        title={preview ? 'Would write' : 'Written'}
        items={report.written}
      />
      <Group
        title={preview ? 'Would remove' : 'Removed'}
        items={report.removed}
      />
      <Group
        title="Kept (edited by hand)"
        items={report.kept}
      />
      <Group
        title="Skipped"
        items={report.skipped}
      />
      <Group
        title="Unchanged"
        items={report.unchanged}
      />
    </div>
  )
}

export function ExportView() {
  const modeGroup = useId()
  const [folder, setFolder] = useState<string | null>(null)
  const [per, setPer] = useState<ExportMode>('page')
  const [writeIndex, setWriteIndex] = useState(true)
  const [report, setReport] = useState<ExportReport | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let current = true
    getCorpusDir()
      .then((dir) => current && setFolder(dir))
      .catch((e: unknown) => current && setError(errorText(e)))
    return () => {
      current = false
    }
  }, [])

  async function run(dryRun: boolean) {
    setError(null)
    setBusy(true)
    try {
      setReport(await runExport(per, writeIndex, dryRun))
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  // A report is about the options it was made with. Changing one makes it stale, so it goes.
  function choose<T>(set: (value: T) => void, value: T) {
    set(value)
    setReport(null)
  }

  return (
    <section aria-labelledby="export-title">
      <h2 id="export-title">Export</h2>
      <p>
        Writes the approved sections to the corpus folder: <code>{folder ?? '...'}</code>
      </p>

      <fieldset>
        <legend>Files</legend>
        <label className="choice">
          <input
            type="radio"
            name={modeGroup}
            checked={per === 'page'}
            onChange={() => choose(setPer, 'page')}
          />{' '}
          One file per page
        </label>
        <label className="choice">
          <input
            type="radio"
            name={modeGroup}
            checked={per === 'section'}
            onChange={() => choose(setPer, 'section')}
          />{' '}
          One file per section
        </label>
      </fieldset>
      <label className="check">
        <input
          type="checkbox"
          checked={writeIndex}
          onChange={(e) => choose(setWriteIndex, e.target.checked)}
        />
        Also write index.jsonl
      </label>

      <div className="tag-actions">
        <button
          type="button"
          disabled={busy}
          onClick={() => void run(true)}
        >
          Preview export
        </button>
        <button
          type="button"
          className="primary"
          disabled={busy}
          onClick={() => void run(false)}
        >
          Export
        </button>
      </div>
      <p className="hint">
        Un-approving a page and exporting again removes its file. Files you edit or add by hand are
        never touched.
      </p>

      {error && (
        <p
          className="error"
          role="alert"
        >
          {error}
        </p>
      )}
      {report && <Report report={report} />}
    </section>
  )
}
