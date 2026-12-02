// Which view to show, kept in the address (#/crawl, #/pages, #/pages?job=3, #/page/12) so the back
// button and a reload keep the place. A plain hash is all this needs, so there is no router package.

export type Route =
  | { view: 'crawl' }
  | { view: 'pages'; jobId: number | null }
  | { view: 'preview'; id: number }
  | { view: 'export' }

export function parseRoute(hash: string): Route {
  const [path = '', query = ''] = hash.replace(/^#/, '').split('?')
  const preview = /^\/page\/(\d+)$/.exec(path)
  if (preview?.[1]) return { view: 'preview', id: Number(preview[1]) }
  if (path === '/export') return { view: 'export' }
  if (path === '/pages') {
    const job = new URLSearchParams(query).get('job')
    return { view: 'pages', jobId: job !== null && /^\d+$/.test(job) ? Number(job) : null }
  }
  return { view: 'crawl' }
}

export function pagesHash(jobId: number | null): string {
  return jobId === null ? '#/pages' : `#/pages?job=${jobId}`
}

export function previewHash(id: number): string {
  return `#/page/${id}`
}
