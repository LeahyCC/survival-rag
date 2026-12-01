import type { Source } from './api'

interface Props {
  sources: Source[]
  showText: boolean
}

export function Sources({ sources, showText }: Props) {
  return (
    <ol className="sources">
      {sources.map((source) => (
        <li
          key={source.n}
          id={`source-${source.n}`}
          className="source"
        >
          <div className="source-head">
            <span className="source-n">[{source.n}]</span>
            <a
              href={`/pdf/${encodeURIComponent(source.file)}#page=${source.page}`}
              target="_blank"
              rel="noreferrer"
            >
              {source.title}, page {source.page}
            </a>
            <span
              className="source-score"
              title="How close this chunk's meaning is to your question (1.0 = same)"
            >
              match {source.score.toFixed(2)}
            </span>
          </div>
          {showText && <p className="source-text">{source.text}</p>}
        </li>
      ))}
    </ol>
  )
}
