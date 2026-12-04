import { type FormEvent, useRef, useState } from 'react'

import Markdown from 'react-markdown'

import { askStream, type Source } from './api'
import { linkCitations } from './citations'
import { Sources } from './Sources'

type Status = 'idle' | 'searching' | 'answering' | 'done' | 'error'

const EXAMPLES = [
  'How long do I boil water to make it safe?',
  'How do I start a fire without matches?',
  'How long do I pressure can snap beans in quart jars?',
  'What should go in an emergency supply kit?',
]

export function App() {
  const [question, setQuestion] = useState('')
  const [asked, setAsked] = useState('')
  const [status, setStatus] = useState<Status>('idle')
  const [answer, setAnswer] = useState('')
  const [sources, setSources] = useState<Source[]>([])
  const [error, setError] = useState<string | null>(null)
  const [showText, setShowText] = useState(false)
  const abort = useRef<AbortController | null>(null)

  const busy = status === 'searching' || status === 'answering'

  async function run(text: string) {
    const q = text.trim()
    if (!q || busy) return
    const controller = new AbortController()
    abort.current = controller
    setAsked(q)
    setAnswer('')
    setSources([])
    setError(null)
    setStatus('searching')

    let failed = false
    try {
      for await (const event of askStream(q, controller.signal)) {
        switch (event.type) {
          case 'sources':
            setSources(event.sources)
            setStatus('answering')
            break
          case 'token':
            setAnswer((a) => a + event.text)
            break
          case 'error':
            failed = true
            setError(event.message)
            break
          case 'done':
            break
        }
      }
    } catch (err) {
      // Pressing Stop aborts the fetch, which throws. That is not an error to show.
      if (!controller.signal.aborted) {
        failed = true
        setError(err instanceof Error ? err.message : String(err))
      }
    }
    setStatus(failed ? 'error' : 'done')
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    void run(question)
  }

  function askExample(example: string) {
    setQuestion(example)
    void run(example)
  }

  return (
    <main>
      <header>
        <h1>Survival RAG</h1>
        <p className="tagline">
          Answers from Army, FEMA, EPA and USDA guides and about 650 Survivor Library books. Runs
          offline.
        </p>
      </header>

      <form
        className="ask"
        onSubmit={onSubmit}
      >
        <label
          htmlFor="question"
          className="visually-hidden"
        >
          Your question
        </label>
        <input
          id="question"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          placeholder="Ask about water, food, shelter, fire, first aid..."
          autoFocus
        />
        {busy ? (
          <button
            type="button"
            onClick={() => abort.current?.abort()}
          >
            Stop
          </button>
        ) : (
          <button
            type="submit"
            disabled={!question.trim()}
          >
            Ask
          </button>
        )}
      </form>

      {status === 'idle' && (
        <div className="examples">
          <p>Try one:</p>
          {EXAMPLES.map((example) => (
            <button
              key={example}
              type="button"
              className="example"
              onClick={() => askExample(example)}
            >
              {example}
            </button>
          ))}
        </div>
      )}

      {status !== 'idle' && (
        <section aria-live="polite">
          <h2 className="asked">{asked}</h2>
          {status === 'searching' && <p className="status">Searching the manuals...</p>}
          {status === 'answering' && !answer && (
            <p className="status">Reading {sources.length} sources and writing the answer...</p>
          )}
          {error && <p className="error">{error}</p>}
          {answer && (
            <div className="answer">
              <Markdown>{linkCitations(answer)}</Markdown>
            </div>
          )}
          {status === 'done' && answer && (
            <p className="warning">
              Check the cited page before relying on any number. Tables are the weak spot.
            </p>
          )}

          {sources.length > 0 && (
            <>
              <div className="sources-head">
                <h3>Sources</h3>
                <label>
                  <input
                    type="checkbox"
                    checked={showText}
                    onChange={(e) => setShowText(e.target.checked)}
                  />{' '}
                  Show the page text for each source
                </label>
              </div>
              <Sources
                sources={sources}
                showText={showText}
              />
            </>
          )}
        </section>
      )}
    </main>
  )
}
