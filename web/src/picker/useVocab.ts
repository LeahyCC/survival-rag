import { useEffect, useState } from 'react'

import { getVocab, type Vocab } from './api'

/** The topic, license and safety lists from the server, or why they could not be read. */
export function useVocab(): { vocab: Vocab | null; error: string | null } {
  const [vocab, setVocab] = useState<Vocab | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let current = true // false once this view is gone, so a late reply cannot set state on it
    getVocab()
      .then((loaded) => {
        if (current) setVocab(loaded)
      })
      .catch((e: unknown) => {
        if (current) setError(e instanceof Error ? e.message : String(e))
      })
    return () => {
      current = false
    }
  }, [])

  return { vocab, error }
}
