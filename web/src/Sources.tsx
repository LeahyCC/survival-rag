import type { Source } from './api'

interface Props {
  sources: Source[]
  showText: boolean
}

// Books before this year predate modern food-safety and medical guidance. Same cut-off as the model's prompt.
const OLD_BEFORE = 1950
const OLD_TITLE = `Published before ${OLD_BEFORE}. Food-safety and medical advice this old may be unsafe today.`

function isOld(year: number | null): boolean {
  return year !== null && year < OLD_BEFORE
}

// Library ids contain slashes (survivorlibrary/canning/x.pdf): encode each part, keep the slashes.
function pdfUrl(file: string): string {
  return `/pdf/${file.split('/').map(encodeURIComponent).join('/')}`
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
              href={`${pdfUrl(source.file)}#page=${source.page}`}
              target="_blank"
              rel="noreferrer"
            >
              {source.title}, page {source.page}
            </a>
            <span
              className={isOld(source.year) ? 'source-year old' : 'source-year'}
              title={isOld(source.year) ? OLD_TITLE : undefined}
            >
              {source.year ?? 'year unknown'}
            </span>
            <span
              className="source-score"
              title="How close the best-matching part of this page is to your question (1.0 = same)"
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
