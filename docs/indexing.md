# Indexing spec

`rag ingest` turns PDFs into something search can use. This page says exactly what it does, what it keeps, and when it has to run again.

```
 sources.toml PDFs ─┐
                    ├─► for each PDF:
 library categories ┘     extract text per page
                          clean it
                          skip near-empty pages
                          split into chunks       ─► cache/<hash>.npy  (vectors for this PDF)
                          embed chunks (or reuse cache)
                                │
                                ▼
                 data/index/chunks.jsonl  +  data/index/vectors.npy
                 (one line per chunk)        (one row per chunk, same order)
```

## Run it

```powershell
uv run rag ingest
```

Then restart `rag serve`. The server loads the index on the first question and keeps it.

| Run | Time |
|---|---|
| Curated PDFs only (11) | about a minute |
| + 16 core library categories (819 PDFs, 158,000 pages) | hours, first time |
| Again with nothing changed | about 35 seconds: every PDF comes from the cache |
| Again after adding a few PDFs | minutes, plus the new PDFs |

The output files are rebuilt every run. Only embedding (the slow part) is skipped for unchanged PDFs. PDFs are read on all cores but one process embeds, in source order, so the output is the same every run.

## What gets read

`all_sources()` in `sources.py` decides:

- every entry in `sources.toml` (files in `data/raw/`)
- every PDF in a finished Survivor Library category (`.done` present) whose name is in `CORE_LIBRARY_CATEGORIES`, or in `RAG_LIBRARY_CATEGORIES` if set (`all` = every category)

Each one becomes a **source** with an id (`fema-are-you-ready.pdf`, or `survivorlibrary/canning/<file>.pdf`), a title and a year. A library book's year comes from its file name. If the name has none, ingest takes the latest copyright year from its first 8 pages (26 of 228 undated books have one). The id is what citations and `/pdf/` links use.

## The steps

### 1. Extract

PyMuPDF `page.get_text()`, one string per page. Tables come out as flat text, one cell per line.

If no page has text (a scan), ingest uses the text `rag ocr` saved in `data/index/ocr/` instead. With nothing saved, the book is skipped. OCR text is rougher: stray letters from the page margins, and the odd misread word.

### 2. Clean (`cleaning.py`)

| Problem | Fix |
|---|---|
| Control characters used as spaces (USDA tables had `\x18`) | become real spaces |
| Running headers and footers (`Complete Guide to Home Canning 1-5`) | a line at the top or bottom of the page that repeats on 30% or more of pages, and has a word of 4+ letters, is removed |
| Contents lines (`Selecting jars ........ 12`) | removed |

Headers are found per PDF, since each repeats its own.

### 3. Skip near-empty pages

Pages with under 80 characters after cleaning are dropped: covers, blank pages, full-page pictures. A PDF where every page is dropped prints `no text layer`.

### 4. Chunk (`chunking.py`)

- up to 1,000 characters each (about 250 words)
- each chunk repeats the last 150 characters of the one before, so a sentence cut at the edge is whole in one of them
- splits at paragraph, then sentence, then word boundaries
- **never crosses a page**, so every citation is one exact page

Each chunk keeps: source id, title, page number (1-based, the PDF's own count, not the printed number), text, year.

### 5. Embed (`embeddings.py`)

- model `qwen3-embedding:0.6b` through Ollama, 32 chunks per call
- 1,024 numbers per chunk, scaled to length 1, so a dot product is the similarity
- documents are embedded as plain text. Questions get an instruction in front ("Given a survival or preparedness question, retrieve passages..."), which this model is trained to expect.
- speed on this PC: about 116 chunks a second

### 6. Cache

Each PDF's vectors are saved to `data/index/cache/<key>.npy`. The key is a hash of the embedding model name plus every chunk's exact text.

```
 same model + same chunks  ──► same key ──► load from cache
 anything changed          ──► new key  ──► embed again
```

So the cache resets itself when it should. A new model, chunk size or cleaning rule all change the text or the model name. Old files are never deleted. Delete `data/index/cache/` to get the space back.

### 7. Save (`store.py`)

- `chunks.jsonl`: one JSON object per line
- `vectors.npy`: one float32 matrix, row *n* belongs to line *n*

The keyword index (BM25) is not saved. It is built from the chunks the first time keyword or hybrid search is used.

Pages are not saved either. When the server loads the index it groups chunks by page, and `join_chunks` (`chunking.py`) rebuilds a page by dropping each repeated overlap. Search and the reranker work on chunks. The answer model gets the whole page of each winning chunk, once per page, cut to `PAGE_MAX_CHARS` (6,000) around the chunk if the page is longer.

## When to run it again

| You changed | Run ingest? |
|---|---|
| Added or removed a PDF, or a category | yes (only new PDFs are embedded) |
| A title or year in `sources.toml` | yes (fast, all cached) |
| `CHUNK_CHARS`, `CHUNK_OVERLAP`, cleaning, `MIN_PAGE_CHARS` | yes, everything is embedded again |
| `EMBED_MODEL` | yes, everything again. Vectors from two models don't mix. |
| Chat model, reranker, `TOP_K`, search mode, prompt | no |

## Limits

- **Memory.** All vectors load into RAM: 4 KB per chunk. 400,000 chunks is about 1.6 GB. The whole library (~5 million chunks) would be 20 GB, which needs a vector database (LanceDB is the likely pick) instead of one numpy file.
- **Scans with no text.** Skipped until `rag ocr` reads them. Run it after adding books, before ingest. It only reads books it hasn't read before.
- **Tables.** Flattened, so a row can split across lines and the model can misread it. See "Tables" in the README's next lessons.
- **Watch for crowding.** More books means more near-matches for every question. A 1917 canning book can outrank the 2015 USDA guide. The reranker and the "newest source wins" prompt rule help. Check with `rag eval --search-only` after every big addition.
- **Twins.** A mirror can hold an older copy of a book you already have. Both get indexed, take two result slots with the same text, and the copy has no year, so "newest wins" can't choose. Survivor Library had 6: FM 21-76 and its cold weather chapter, and four parts of the USDA canning guide. They are in `LIBRARY_SKIP` (`config.py`).

  After a big addition, run `uv run rag ingest` and then `uv run rag twins`. It lists the books that share the most 8-word runs with an official guide. Real twins share 30 to 94%, everything else under 10%. Add any flagged book to `LIBRARY_SKIP` and ingest again.

| Index | Search score | MRR | Answers |
|---|---|---|---|
| Curated only (11 PDFs) | 36/36 | 0.891 | 40/40 |
| + 16 library categories, with twins | 28/36 | 0.412 | not run |
| + 16 library categories, twins skipped | 30/36 | 0.479 | 34/40 |

The search score only credits the curated page a test names, so a right page from a library book counts as a miss. Of the 6 failed answers, only 1 is a real loss: the flood question lost FEMA's "six inches of moving water". The other 5 are answers the test set wasn't written for (see the README's score history).

## Next: the corpus folder

The Corpus Picker writes approved web pages to `M:\AI\Bots\survival-rag\corpus\<host>\*.md`, each with front matter (`source_url`, `title`, `license`, `topic`, `safety_tags`, `content_hash`). Ingest doesn't read them yet. To add them:

1. In `all_sources()`, add one source per `.md` file listed in `corpus/index.jsonl`. Id: the path relative to the corpus folder. Title: `title`. Year: none. `date_fetched` is when we crawled the page, not when it was written, so it must not count as "newer" in the prompt rule.
2. In ingest, read markdown instead of PDF pages. Strip the front matter. Use each `##` section where a PDF would use a page, so a citation points at a section.
3. Citations link to `source_url` instead of `/pdf/`, which means one new field on the chunk and a small change in the web app's source card.
4. Carry `safety_tags` onto the chunk, so the prompt can warn on `medical-verify` and `never-eat` sources.

The cache works unchanged: it only looks at chunk texts.
