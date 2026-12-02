import { useEffect, useState } from 'react'

import { CrawlView } from './CrawlView'
import { ExportView } from './ExportView'
import { PagesView } from './PagesView'
import { Preview } from './Preview'
import { pagesHash, parseRoute, type Route } from './route'

function useRoute(): Route {
  const [route, setRoute] = useState(() => parseRoute(window.location.hash))
  useEffect(() => {
    const onChange = () => setRoute(parseRoute(window.location.hash))
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])
  return route
}

export function PickerApp() {
  const route = useRoute()

  return (
    <main className="picker">
      <header className="picker-head">
        <h1>Corpus Picker</h1>
        <nav aria-label="Views">
          <a
            href="#/crawl"
            aria-current={route.view === 'crawl' ? 'page' : undefined}
          >
            Crawl
          </a>
          <a
            href={pagesHash(null)}
            aria-current={route.view === 'pages' ? 'page' : undefined}
          >
            Pages
          </a>
          <a
            href="#/export"
            aria-current={route.view === 'export' ? 'page' : undefined}
          >
            Export
          </a>
        </nav>
      </header>

      {route.view === 'crawl' && <CrawlView />}
      {route.view === 'pages' && <PagesView jobId={route.jobId} />}
      {route.view === 'preview' && <Preview pageId={route.id} />}
      {route.view === 'export' && <ExportView />}
    </main>
  )
}
