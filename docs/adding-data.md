# Adding data

The RAG can only answer from what it has read. This page shows each way to give it more, and what happens to the data after that.

```
 one PDF ─────────────► data/raw/ + sources.toml ─┐
                                                  │
 a PDF website ───────► rag fetch-library ────────┼──► rag ingest ──► data/index/ ──► answers
   (survivorlibrary)    data\survivorlibrary      │       (see indexing.md)
                                                  │
 web pages ───────────► Corpus Picker ──► corpus folder ──✗  not read by ingest yet
```

**Web pages don't reach answers yet.** The Corpus Picker crawls, cleans, tags and exports pages, but `rag ingest` only reads PDFs. Until it learns to read the corpus folder ([indexing.md](indexing.md#next-the-corpus-folder)), anything you approve in the picker sits unused.

## 1. Add one PDF

```powershell
copy "C:\Downloads\fm-4-25-11-first-aid.pdf" data\raw\
```

Add an entry to `sources.toml`:

```toml
[[source]]
file = "fm-4-25-11-first-aid.pdf"   # name in data/raw/
title = "US Army First Aid (FM 4-25.11)"
year = 2002                          # shown on citations; newer sources win when they disagree
url = "https://..."                  # optional: lets `rag fetch` download it on a fresh clone
```

Then:

```powershell
uv run rag ingest
uv run rag search "how to apply a tourniquet"
```

`rag search` shows what comes back without the model. If your new pages show up, it worked. Then restart `rag serve`, because it loads the index once.

Before you add it, check that the text can be selected in a PDF viewer. A scan with no text layer gives 0 chunks (ingest prints `no text layer`). Run `uv run rag ocr` to read it with Tesseract, then ingest again.

## 2. Mirror a PDF website

This is how the 11,686 Survivor Library books came in. `src/survival_rag/library.py` is the example to copy.

```
 category index page
   │  find every category link
   ▼
 category page ──► find the bulk ZIP link
   │
   ▼
 download ZIP (resumable) ──► keep the PDFs ──► .done marker ──► delete ZIP
```

Run it:

```powershell
uv run rag fetch-library                  # all 170 categories, ~1 day
uv run rag fetch-library canning food     # just these
```

A stopped run continues where it left off. Categories with `.done` are skipped, and half-finished downloads resume.

### Checklist for a new site

Do these in order before writing any code:

1. **Read the rules.** Fetch `/robots.txt` and skim the site's terms. Survivor Library had no robots.txt and says its books are public domain.
2. **Look for a bulk download.** One ZIP per category was 170 requests instead of 11,500. Check for ZIPs, torrents or an API before scraping page by page.
3. **Look at the raw HTML,** not the page in a browser. Survivor Library's ZIP links have no quotes around them (`href=https://...zip`), which broke the first regex.
4. **Test that it can resume.** Send a request with a `Range: bytes=1000-` header. A `206` reply means a dropped download can continue instead of starting over.
5. **Be polite.** Use a few downloads at a time (we use 3), a pause between pages (1 second), and an honest User-Agent. Stop if the site answers 429 or 503.
6. **Expect drops.** About a third of our long downloads were cut off. Retry with longer waits (30 s, 60 s, ...) and resume each time. We use 6 tries.
7. **Don't trust what you download.** A ZIP can contain `../../` paths or `.exe` files. `extract_pdfs` keeps only the file name and only `.pdf` files.
8. **Get metadata from somewhere.** We read the year from the file name (`bread-1918.pdf` gives 1918) and make the title from the rest. If a site puts dates on its pages instead, scrape them there.
9. **Keep it out of Git.** Big data goes in `data\` (Git ignores it) or on another drive through the `RAG_*_DIR` settings, never in a commit.
10. **Check for twins.** Big collections copy well-known books. Survivor Library had older copies of the Army survival manual and the USDA canning guide. Skip copies of books you already have (see "Twins" in [indexing.md](indexing.md#limits)).

### Index it

Downloading doesn't make a book searchable. Only the categories in `CORE_LIBRARY_CATEGORIES` (`config.py`) are indexed: 16 survival ones. To index other categories for one run:

```powershell
$env:RAG_LIBRARY_CATEGORIES = "canning,beekeeping"
uv run rag ingest
```

To add one for good, add it to `CORE_LIBRARY_CATEGORIES`.

A new mirror needs one more step. `all_sources()` in `sources.py` lists everything ingest reads. Add your site's books there, the way `list_books()` adds Survivor Library's.

Then check for twins: `uv run rag twins` lists books that copy an official guide. See [indexing.md](indexing.md#limits).

## 3. Web pages: the Corpus Picker

For sites made of HTML pages, not PDFs.

```
 crawl ──► clean ──► stage ──► review + tag ──► approve ──► export
 1 site    HTML to   SQLite    web page on      needs a     markdown files in
 robots.txt markdown  picker.db 127.0.0.1:8001  topic +     data\corpus
 1-2 s waits                                    license
```

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start-picker.ps1
```

Open http://127.0.0.1:8001, crawl a site, tick the sections worth keeping, tag them, approve, then Export. The full reference, with every command, is in the [README](../README.md#corpus-picker).

Two things to know:

- **It stops on a block.** A 403, 429, 503 or challenge page ends the crawl. Don't work around it.
- **License matters.** US government sites (ready.gov, cdc.gov, usda.gov) are public domain. "Unknown" asks you to confirm, because you may not be allowed to keep the text.

Remember the warning at the top: exported pages are not indexed yet.

## Which way to pick

| You have | Use |
|---|---|
| A handful of PDFs | Way 1 |
| A site with hundreds of PDFs | Way 2: copy `library.py` |
| A site of articles or guides | Way 3, once ingest reads the corpus folder |
| Scanned books with no text | `rag ocr`, then `rag ingest` |

## After adding anything

```powershell
uv run rag eval --search-only
```

Run it before and after. New books can push the right page out of the top results. If the score drops, the new data is crowding out the old (see the "watch for crowding" note in [indexing.md](indexing.md#limits)).
