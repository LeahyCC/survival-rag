import { useEffect, useRef } from 'react'

/**
 * Asks before approving text whose license is unknown. A real modal dialog: it traps the keyboard
 * focus, Escape closes it, and Cancel has the focus so Enter does the safe thing.
 * Mount it only while the question is open.
 */
export function ConfirmUnknownLicense({
  count,
  onConfirm,
  onCancel,
}: {
  count: number
  onConfirm: () => void
  onCancel: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)

  useEffect(() => {
    const element = dialog.current
    if (element && !element.open) element.showModal()
  }, [])

  return (
    <dialog
      ref={dialog}
      className="confirm"
      aria-labelledby="confirm-title"
      onCancel={(e) => {
        e.preventDefault() // let our state close it, so the page and the dialog cannot disagree
        onCancel()
      }}
    >
      <h3 id="confirm-title">License unknown</h3>
      <p>
        {count === 1 ? 'This page has' : `${count} of these pages have`} license unknown: we may not
        be allowed to keep this text. Check the site&apos;s terms first.
      </p>
      <p>Approve anyway?</p>
      <div className="confirm-buttons">
        <button
          type="button"
          autoFocus
          onClick={onCancel}
        >
          Cancel
        </button>
        <button
          type="button"
          onClick={onConfirm}
        >
          Approve anyway
        </button>
      </div>
    </dialog>
  )
}
