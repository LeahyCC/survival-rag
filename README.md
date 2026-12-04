# survival-rag

Ask survival, preparedness, food and water questions. Answers come from real field manuals and guides, with the page cited. Runs fully offline once set up.

```
 PDFs in data/raw/
   │  rag ingest
   │    1. split each page into ~1000 character chunks
   │    2. embed each chunk (text -> vector of numbers)
   ▼
 data/index/  (chunks.jsonl + vectors.npy)
   │  rag ask "question"
   │    3. embed the question, find the closest chunks
   │    4. local LLM answers from those chunks only, citing [n]
   ▼
 answer + sources
```

## Setup

Needs [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com) running. The default chat model, Qwen3.8 27B, is an 18 GB download and was tested on one 32 GB GPU. Use another with `$env:RAG_CHAT_MODEL = "qwen3.5:9b"` (it misreads some tables).

```powershell
ollama pull qwen3-embedding:0.6b   # turns text into vectors
ollama pull qwen3.5:9b             # scores search results (the reranker)
ollama pull qwen3.8:27b-q4_K_M     # writes the answers
uv sync
uv run rag fetch     # download the PDFs listed in sources.toml
uv run rag ocr       # read scanned books (needs Tesseract, see below)
uv run rag ingest    # build the index
```

Scanned books have no text to read, so `rag ocr` reads the page images with [Tesseract](https://github.com/UB-Mannheim/tesseract/wiki) and saves the text in `data/index/ocr/`. Install it once with `winget install --id UB-Mannheim.TesseractOCR -e`. Skip `rag ocr` and the scans are simply left out.

## Use

```powershell
uv run rag ask "how long do I boil water to make it safe"
uv run rag ask                      # chat loop
uv run rag search "snare traps"     # see what gets retrieved, no LLM
```

`rag search` is the main debugging tool. When an answer is bad, check whether the right chunks came back first.

## Survivor Library

`rag fetch-library` mirrors [survivorlibrary.com](https://www.survivorlibrary.com/index.php/main-category-index/): 170 categories, about 11,500 PDFs, about 183 GB. It downloads one ZIP per category, 3 at a time (`--workers`), keeps the PDFs and deletes the ZIP. A stopped run picks up where it left off.

```
 data\survivorlibrary\    (RAG_LIBRARY_DIR to put it on a bigger drive)
   pdfs\<category>\*.pdf
   pdfs\<category>\.done      finished, skipped next run
   zips\<category>.zip.part   in progress
```

```powershell
uv run rag fetch-library              # everything (~1 day: ~1 MB/s per download, 3 at a time)
uv run rag fetch-library food canning # just these
```

**Everything is downloaded, but only some is indexed.** `rag ingest` indexes the curated `sources.toml` files plus 16 core survival categories (`CORE_LIBRARY_CATEGORIES` in `config.py`). Most of the library is not survival (radio magazines, law, architecture). `$env:RAG_LIBRARY_CATEGORIES = "all"` indexes all of it, but that's about 5 million chunks: it needs a vector database first (see docs/indexing.md). The web app can open any downloaded book, indexed or not.

**Old books.** Most of the library is from 1850 to 1925. Some of it is unsafe by today's standards (1917 "cold pack" canning, the opium folder). So:

- the year is read from the file name (`war_time_bread-1918.pdf`), or from a copyright line on the first pages, and shown on every citation, or "year unknown"
- the model is told to follow the newest source when sources disagree, and never to give pre-1950 food-safety or medical advice as current practice
- the web app marks pre-1950 sources with an orange year badge

## Test set

`evals/questions.toml` holds 51 questions: 21 basic, 20 hard (table lookups by row and column, two sources that disagree, everyday wording like "string beans", and near misses the sources don't cover) and 10 library (answered only by Survivor Library books). Each lists every PDF page known to state the fact, and which facts the answer must contain. Every fact was checked against its page. The three levels are scored separately. Answers run at temperature 0, so two runs on the same index give the same score.

```powershell
uv run rag eval --search-only   # seconds: did search find the right page?
uv run rag eval                 # about a minute: also checks each answer
uv run rag eval --only can-green-beans-time
```

```
 search  answer  case
     #1    pass  water-boil
   miss    FAIL  can-green-beans-time   missing: 25 min
 ...
search  19/21 found the right page  (was 18)
answer  20/22 correct               (was 19)
```

`#1` means the right page came back first. MRR (mean reciprocal rank) sums that up: 1.0 means always first, 0.5 means always second. Each run is saved to `data/evals/` with the settings that produced it, and the summary shows the previous score in brackets. Run it before and after every change.

### Score history

| Date | Change | Search | MRR | Answers |
|---|---|---|---|---|
| 2026-11-30 | baseline | 19/21 | 0.742 | 20/22 |
| 2026-11-30 | strip running headers and contents lines | 19/21 | 0.746 | 20/22 |
| 2026-11-30 | keyword search only (BM25) | 17/21 | 0.601 | not run |
| 2026-11-30 | hybrid: vector + keyword, merged | 19/21 | 0.617 | not run |
| 2026-12-01 | vector + rerank (qwen3.5:9b judges 30, keeps 6) | 21/21 | 0.861 | 22/22 |
| 2026-12-01 | same, 27B as the judge | 21/21 | 0.837 | not run |
| 2026-12-01 | 18 hard cases added (40 total) | 36/36 | 0.891 | 40/40 |
| 2026-12-01 | + survivorlibrary food books, years on citations (8,665 chunks, 7x) | 36/36 | 0.891 | 40/40 |
| 2026-12-02 | + 16 core library categories (247,189 chunks, 28x) | 28/36 | 0.412 | not run |
| 2026-12-02 | same, 4 library copies of curated books skipped | 30/36 | 0.479 | 34/40 |
| 2026-12-02 | same, run again unchanged (answers at temperature 1) | 30/36 | 0.479 | 32/40 |
| 2026-12-02 | **new test set** (51 cases, every page that states each fact, answers at temperature 0) | 44/47 | 0.722 | 47/51 |
| 2026-12-02 | same, rabbit case pooled, refusal check fixed | 45/47 | 0.733 | 49/51 |
| 2026-12-02 | rerank whole pages, answer from whole pages (tried, dropped) | 42/47 | 0.731 | 48/51 |
| 2026-12-02 | **rerank chunks, answer from their whole pages** | 45/47 | 0.727 | 50/51 |
| 2026-12-02 | same, rescored: boil case accepts "3-minute" | 45/47 | 0.727 | 51/51 |
| 2026-12-03 | same, rescored: 6 more right pages, "do not state" counts as refusing | 45/47 | 0.729 | 51/51 |
| 2026-12-03 | Qwen3-Reranker-4B scores 30 chunks instead of the 9B judge (tried, removed) | 44/47 | 0.738 | 50/51 |
| 2026-12-03 | same, 100 chunks | 44/47 | 0.739 | 50/51 |
| 2026-12-03 | 9B judge, 4 pages instead of 6 (tried, dropped) | 43/47 | 0.729 | 49/51 |
| 2026-12-03 | 9B judge, 10 pages (tried, dropped) | 45/47 | 0.737 | 50/51 |
| 2026-12-03 | 9B judge, drop pages scored under 6 of 10 (tried, dropped) | 44/47 | 0.733 | 50/51 |
| 2026-12-03 | Qwen3-Reranker, drop pages scored under 0.5 (tried, dropped) | 43/47 | 0.734 | 49/51 |
| 2026-12-03 | 9B judge, best page last, or best at both ends (tried, dropped) | 45/47 | 0.737 | 50/51 |
| 2026-12-03 | **official guides win the judge's ties** | 45/47 | 0.862 | 51/51 |
| 2026-12-03 | Qwen3-Reranker, official guides +0.2 (tried, dropped) | 45/47 | 0.823 | 50/51 |
| 2026-12-03 | each source labeled "current official guide", "old book" or "undated book" (tried, dropped) | 45/47 | 0.737 | 50/51 |
| 2026-12-03 | copyright years for 26 undated books, 2 more twins skipped, 167 scans read with OCR (+82,843 chunks) | 45/47 | 0.862 | 51/51 |

**A real reranker was faster, not better.** Qwen3-Reranker-4B is trained only to score (question, passage) pairs, and it scores 30 chunks in 0.9 s against the 9B judge's 2.6 s, so a full eval drops from 408 s to 324 s. It put a right page first more often, but answers fell from 51 to 50: for "string beans in pint jars" it ranked a dry beans page first (75 minutes for pints) because that chunk never says "dry". Fetching 100 candidates instead of 30 did not help and cost 2.9 s a question. Showing it the book title made it worse, and so did scoring whole pages. It was kept as an option through steps 1.3 and 1.4, never beat the judge, and was removed on 2026-12-03 with PyTorch.

**Official guides win ties.** The judge gives whole numbers, so six or more passages often tie at 10, and a 1917 canning book could take a slot ahead of USDA. Now an official guide (USDA, EPA, FEMA, the Army manual) goes first on a tie. A library book the judge scored higher still wins. Answers stayed 51/51 and flood's right page moved from 6th to 2nd. Read the MRR jump (0.737 to 0.862) with care: most of the first 40 questions were written from those same guides, so favoring them raises the score almost by itself. The 10 library questions ranked exactly as before. Labeling each source's tier in the prompt didn't help, and boosting the guides didn't save the Qwen reranker either.

**Six pages, best first, no score cutoff is still the best setting.** A cutoff sounds like a way to cut noise, but the reranker is wrong exactly where it matters: flood's right page scored only 5 of 10 with the judge (0.09 with Qwen), so any cutoff throws it away. Four pages lost flood too. Ten pages, and the "lost in the middle" orders (best page last, or best at both ends), each failed the 1,200 m boiling case, which hangs on how the model words two disagreeing sources. That case is fragile, so those three are "no better", not proven worse. These rows replayed the saved reranker scores, so only the page choice changed.

It also found 6 right pages the test had missed (pooling only looked for exact words like "volva"; the 1947 book says "a thin cup around the base"), so the test now lists them, and every run above was rescored. That's a test change made after seeing results, but each page is quoted in `questions.toml`.

**Whole pages fixed flood, but only when the reranker still reads chunks.** Flood failed because "six inches of moving water" ends a chunk about insurance, so search found the next chunk on the page instead. Giving the answer model the whole page fixes that. The first try also had the reranker score whole pages, and it lost two right pages: the 9B judge scored the FEMA generator chunk 10 but its whole page (3,100 characters, mostly other hazards) only 5. So the reranker scores chunks and only the winners grow into pages. A full eval takes 408 s, up from 351 s, because the answer prompts are longer.

**The library broke the old test set, so it was rebuilt** (see [docs/improvement-plan.md](docs/improvement-plan.md), phase 0). Each case used to name one curated page, so a right page in a library book counted as a miss. Now `expect` lists every page that states the fact, found by pooling the top 100 results and reading each page. Answers run at temperature 0: at the default of 1, two identical runs scored 34 and 32. Rows from "new test set" on are not comparable with the rows above. The new set fails 2 cases, both real search problems: green beans (the right page ranks 36th, outside the 30 the reranker sees) and flood (the "six inches" line ends a chunk about insurance, so search finds the next chunk instead).

The last row changed the test after seeing its failures, so read it with that in mind. The rabbit case was written without pooling, and the newer books (1917, 1922) say 30 days, which the answer gave. The freeze-dried answer did refuse ("do not specifically mention"), but the refusal check needed the exact words "do not mention".

Before reranking, both failures were search misses: "green beans" (USDA says snap beans) and "poison signs" (the list is on page 103, search goes elsewhere). Every time search found the page, the answer was right. So search is the part to improve, not the model.

**Keyword search did not pay off here.** Hybrid found the poison page but lost hypothermia: the question says "hypothermic", the manual says "hypothermia", and keyword search sees two different words. Giving keyword less weight in the merge never beat vector alone. Keyword search shines on exact codes and names (part numbers, "FM 21-76"); these questions use everyday words. Vector stays the default. Try the others with `$env:RAG_SEARCH = "hybrid"` or `"keyword"`.

Both missed pages ranked 10th in the top 30, just outside the 6 the model sees. A reranker fixed both:

```
 vector search: top 30 in milliseconds (blurry: one vector per chunk, made before any question)
      │
 reranker: qwen3.5:9b reads question + passage together, rates each 0-10   (~2.5 s)
      │
 best 6 ──► answering model
```

The 9B judge beat the 27B (MRR 0.861 vs 0.837) and is 3 times faster. Turn reranking off for one run with `$env:RAG_RERANK = "0"`.

Careful with tuning: 21 questions is a small set. A setting that wins by one question may not win on the next 21.

**The hard set passed 18/18, and that says more about the test than the system.** Every question was written by someone who had just read the page it tests, so the wording sits close to the source. Real questions will be harder. The best next questions come from someone who has not read the PDFs: write 10 the way you'd really ask them, then add the page and facts afterwards.

Two lessons from writing them:

- **Check every page before calling a topic absent.** A "the sources don't cover generators" case was wrong: FEMA page 15 covers them. The check had only looked at the top 4 search hits.
- **Sources can disagree with themselves.** EPA says boil 3 minutes "above 5,000 feet (1,000 meters)", but 5,000 feet is about 1,500 meters. At 1,200 m the answer depends on which number you read.

Answers are checked by whole-phrase matching. An early version used plain substring matching and passed an answer that said 75 minutes, because "25 min" matched inside "20-25 minutes". If phrase matching gets too fiddly, the next step is an LLM judge: a second model call that grades each answer against the expected fact.

## Web app

```
 browser (React, web/)  ──POST /api/ask──►  rag serve (FastAPI, server.py)  ──►  Ollama
        ▲                                         │
        └──── sources first, then the answer ─────┘   streamed as JSON lines
```

Build once, then one command runs everything on http://127.0.0.1:8000:

```powershell
npm --prefix web install
npm --prefix web run build
uv run rag serve
```

To work on the frontend with hot reload, run `uv run rag serve` and `npm --prefix web run dev` in two terminals, then open http://localhost:5173.

## Corpus Picker

Goal: crawl a site, preview the cleaned text, tick what to keep, tag it, then export only the approved pages to a corpus folder. Steps 1 (the fetcher), 2 (the cleaner), 3 (staging), 4 (the web page), 5 (tags) and 6 (export) exist. `rag ingest` does not read the corpus folder yet. The quickest way in is step 4, below; steps 1 to 3 are the command line pieces under it. Step 1:

```powershell
uv run rag picker-crawl https://www.ready.gov/drought --max-pages 5 --save-dir $env:TEMP\crawl-out
```

Each page is cleaned and staged in a database (step 3, below). `--save-dir` also writes each page's HTML to a folder, which step 2 reads; it points outside the repo on purpose, so crawled pages never end up in Git. Start from the site's real host (`https://www.ready.gov`, not `https://ready.gov`): a redirect to another host is skipped.

It prints one line per URL (status and size, or why it was skipped). It stays on one host, obeys robots.txt (including `*` and `$` rules), waits 1 to 2 seconds between requests, and refuses private and local addresses. If the site answers 403, 429 or 503, or serves a challenge page, the whole crawl stops and says so. It never retries or works around a block.

Step 2 turns a saved page into clean markdown and sections (one per h2, or h3 if the page has no h2):

```powershell
uv run rag picker-clean $env:TEMP\crawl-out\001-www.ready.gov_drought.html --url https://www.ready.gov/drought
```

It prints the title, each section's heading with its line count, then the full markdown. Menus, headers, footers, sidebars, ads, cookie banners, share widgets and "related content" blocks are removed. Headings, lists, tables, links, bold and italic stay. The output has no HTML: scripts, frames, forms and event handlers are dropped, and only http, https and mailto links survive. It is `clean.py`, built on selectolax and markdownify (trafilatura dropped headings on our test pages).

Step 3 is staging: a SQLite database that holds every crawled page (raw HTML, cleaned markdown and sections) until you approve it. `rag picker-crawl` fills it. A page already staged is never requested again, even on a later run, so repeat crawls are free and polite.

```powershell
uv run rag picker-list                      # id, status, duplicate flags, title and URL, then counts by status
uv run rag picker-list --status staged --search drought
```

- **Where:** `picker.db` in `data\staging`. Set `RAG_PICKER_STAGING_DIR` to move the folder.
- **Duplicates:** a page or section with the same text as an earlier one (spacing aside) is flagged `dup of <id>`. A page that shares about 90% of another page's words is flagged `near <id>` with its score. Flags only mark them; nothing is deleted.
- **Re-crawling:** a page whose text did not change keeps its status. If the text changed, it goes back to `staged`, because what you approved is no longer what is stored.
- **Undo:** delete `picker.db` (and the `-wal` and `-shm` files beside it). Nothing else is touched.

Step 4 is the web page: crawl a site, read the cleaned text beside the original, and tick what to keep.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start-picker.ps1
```

Then open http://127.0.0.1:8001. The script builds `web/` the first time (delete `web/dist` to rebuild), then runs `uv run rag picker`.

```
 Crawl: URL, page limit (1 to 500), depth limit (0 to 5)  ->  live list: fetched, skipped, blocked
 Pages: search, status filter, duplicates only, tick rows, Approve / Reject / Back to staged
 Preview: cleaned text (tick a section or the whole page)  |  original page (stored copy, no scripts)
```

- **Where:** the same `picker.db` as steps 1 to 3 (see above), so the command line and the page see the same pages. Nothing else is written.
- **One crawl at a time.** A second one answers "already running". A block (403, 429, 503 or a challenge page) ends the crawl and shows in red. Do not retry it.
- **Ticks:** ticking a page sets all its sections. Ticking one section changes only that section, and the page's own status stays as it was. Export (step 6) reads the section ticks.
- **Safe by default:** it listens on 127.0.0.1 only (`--port` to change it; 8000 is `rag serve`). Every request must name `127.0.0.1` or `localhost` as its host, and every change needs a token that is new at each start, so another website cannot drive it. The original page is the stored copy with scripts, frames and off-page links stripped, shown in a sandboxed frame that cannot load anything. Scraped text is never shown as HTML.
- **Undo:** approvals are rows in `picker.db`, so "Back to staged" undoes them. To undo everything, stop the page and delete `picker.db` (and its `-wal` and `-shm` files).
- **Working on it:** the picker runs from the build, not the Vite dev server. After a change run `npm --prefix web run build`, then `uv run rag picker`. Its API only accepts its own host and origin (127.0.0.1:8001 or localhost:8001), so it cannot sit behind the dev server's proxy, and those checks are not loosened for dev.

Step 5 is tags. **A page needs at least one topic and a license before it can be approved**, and so does any of its sections. Tags sit on the page, and its sections use them. The rule is enforced in staging, not only in the page: a bulk approve with one untagged page approves none of them and names the pages that need tags. Reject and "Back to staged" never need tags.

```
 Preview: Tags panel above the sections (topics, license, safety tags, Save tags)
 Pages:   Topic and License columns, filters (topic, license, Untagged only), "Tag ticked pages"
```

- **Topics** (one or more): water, first aid, food, shelter, fire, navigation, weather, radio, power, tools, sanitation, security, disaster prep, other.
- **License** (exactly one): public domain, CC BY, CC BY-SA, non-commercial, unknown. **Unknown needs a confirm.** It means we could not tell, so we may not be allowed to keep the text. The page shows a warning and asks before approving, and the API refuses (409) unless the request says `confirm_unknown_license: true`. Check the site's terms first.
- **Safety tags** (any that apply), for the answers the RAG gives later:
  - *Medical, verify*: health advice to check against a trusted medical source.
  - *Never eat on RAG advice*: mushrooms and wild plants, where a wrong guess can kill.
  - *Historical, pre-1930 source*: old text, so methods, doses and limits may be out of date.
  - *Community advice*: written by hobbyists, not an official body.
- **Taking tags away after approving** sends the page and its approved sections back to `staged`, and the page says so ("Moved back to staged: tags no longer allow approval."). That happens when the topics run out, the license is removed, or the license is changed to unknown (which then needs the confirm again). Switching between known licenses, or dropping one of several topics, keeps the approval.
- **Re-crawling** keeps your tags when a page's text changes. They describe the source, not the text. The status still goes back to `staged`.
- **Upgrading:** an older `picker.db` upgrades itself on start and keeps its pages and statuses. Its pages start with no tags, so tag them before approving more. Pages that were already approved stay approved.
- **Site presets:** `picker_presets.toml` at the repo root gives a site's tags a head start. When a page is staged for the first time and its host has a preset, the tags are filled in and the page says so ("filled in from the preset"), so you still check them. A preset never changes tags that are already on a page, and saving the tags yourself clears the mark. The file ships with one entry, `www.ready.gov` (public domain, disaster prep: US government work).

To add a site, add an entry:

```toml
[[preset]]
host = "www.cdc.gov"            # the exact host, no https:// and no path. "cdc.gov" does not match "www.cdc.gov".
topics = ["first-aid"]
license = "public-domain"
safety_tags = ["medical-verify"]
```

The words are checked against the lists above when the picker starts. A mistake stops it with a message that names the entry, for example `picker_presets.toml, entry 2 (host "www.cdc.gov"): topic "wter" is not allowed`.

Step 6 is export: write what you approved to the corpus folder. Nothing else ever writes there.

```powershell
uv run rag picker-export --dry-run          # show what would change, write nothing
uv run rag picker-export                    # one file per page (default), plus index.jsonl
uv run rag picker-export --per section      # one file per approved section
uv run rag picker-export --no-index         # skip index.jsonl
```

The page has the same thing under Export: a per page or per section choice, "Preview export" (a dry run) and "Export".

```
 staging (approved sections)  ->  <corpus>/<host>/<slug>-<id8>.md
                                  <corpus>/index.jsonl
                                  <corpus>/.picker-manifest.json
```

- **Where:** `data\corpus`. Set `RAG_PICKER_CORPUS_DIR` to move it. The folder is made only when there is something to write. **`rag ingest` does not read it yet.**
- **What goes in:** only approved sections, and only for pages that still pass the tag rule (a topic and a license). A half approved page exports just its approved sections. A page that fails is skipped and listed, never written.
- **Per page or per section:** per page is one file holding that page's approved sections in order. Per section is one file for each approved section. Switching between them removes the old files and writes the new ones.
- **File names:** `<host>/<slug>-<id8>.md` for a page, `<host>/<slug>-<id8>--<position>-<heading>.md` for a section. `slug` is the URL path (a to z, 0 to 9 and hyphens, up to 80 characters) and `id8` is the first 8 characters of the sha256 of the address, so two pages never share a name and a re-crawl with new text keeps the same name. Real examples: `www-ready-gov/drought-40c394f7.md` and `www-ready-gov/drought-40c394f7--1-before-a-drought.md`. Every path is checked to be inside the corpus folder before anything is written.
- **File format:** YAML front matter, then the markdown. Every value is written as JSON, which is valid YAML, so a title with quotes, colons or `---` cannot break it.

  ```
  ---
  source_url: "https://www.ready.gov/drought"
  title: "Drought"
  date_fetched: "2026-12-02"
  license: "public-domain"
  topic: ["disaster-prep"]
  safety_tags: []
  content_hash: "257d91..."
  section_title: null
  ---
  ```

  `content_hash` is the sha256 of the body. `section_title` is the heading in per section mode, and `null` in per page mode and for an intro section.
- **index.jsonl:** one JSON line per exported file, sorted by path, with the same fields plus `path` (relative to the corpus folder). Rewritten only when it changes.
- **Running it again:** a file is written only if its bytes would change, through a temp file and a rename, so a crash never leaves half a file. A second run writes nothing.
- **Undo:** the manifest `.picker-manifest.json` lists each file the picker wrote and a hash of it. Un-approve a page, then export again, and its file is removed. A file that is not in the manifest (yours) is never touched. A picker file you edited by hand is neither overwritten nor deleted: it is listed as "kept". To undo everything, delete the corpus folder and `picker.db` (and its `-wal` and `-shm` files).

## Where things live

| File | Job |
|---|---|
| `sources.toml` | the curated documents to download and index, with years |
| `library.py` | mirror survivorlibrary.com, read titles and years from file names |
| `src/survival_rag/config.py` | models, chunk size, top k |
| `cleaning.py` | fix PDF text, drop running headers and contents lines |
| `chunking.py` | split text into overlapping chunks |
| `embeddings.py` | text to vectors through Ollama |
| `store.py` | save vectors, search in vector, keyword or hybrid mode |
| `keyword.py` | BM25 keyword search and rank fusion (hand-written, ~60 lines) |
| `rerank.py` | rate the top 30 with a chat model, official guides win ties, keep the best 6 pages |
| `picker/` | Corpus Picker: `guard.py` (private-address check), `robots.py`, `fetch.py` (crawl), `clean.py` (HTML to markdown sections), `staging.py` (SQLite staging, duplicate flags, crawl jobs), `tags.py` (the tag lists, the approval rule, site presets), `export.py` (writes the approved sections to the corpus folder: names, manifest, index), `server.py` (the picker's HTTP API and host, token and header checks), `original.py` (makes a stored page safe to show in the frame) |
| `ingest.py` | PDFs to index, with a vector cache per PDF in `data/index/cache/` |
| `docs/` | `adding-data.md` (every way to add data), `indexing.md` (the ingest spec) |
| `ask.py` | retrieve, build the prompt, stream the answer |
| `server.py` | HTTP API for the web app, serves the PDFs and the built app |
| `evals/questions.toml` | the test set |
| `evals.py`, `scoring.py` | run the test set, score search and answers |
| `web/src/` | React app: `App.tsx` page, `api.ts` stream reader, `Sources.tsx` source cards |
| `picker_presets.toml` | Corpus Picker: tag defaults per site (host, topics, license, safety tags) |
| `web/src/picker/` | Corpus Picker page (`picker.html`): `PickerApp.tsx` views, `CrawlView.tsx`, `PagesView.tsx`, `Preview.tsx`, `ExportView.tsx`, `TagsEditor.tsx` (the tag form), `ConfirmUnknownLicense.tsx`, `api.ts` (checked replies) |
| `scripts/start-picker.ps1` | build the web app if needed, then run `rag picker` |

## Add a document

Put a PDF in `data/raw/`, add a `[[source]]` entry in `sources.toml` (leave out `url`), then `uv run rag ingest`. Only new PDFs are embedded; the rest come from the cache.

More ways in (mirroring a PDF site, web pages) are in [docs/adding-data.md](docs/adding-data.md). What `rag ingest` does step by step, and when to rerun it, is in [docs/indexing.md](docs/indexing.md).

## Known limits

**Check the cited page for any number that matters** (canning times, pressures, doses). PDF tables come out as flat text and the model can misread them:

- `qwen3.5:9b` gave the pint time (20 min) for quart jars of green beans. USDA says 25.
- The 27B default gets 25, but still mixed up weighted-gauge pressure above 1,000 ft.
- Word mismatch: USDA says "snap beans", people say "green beans". Before reranking, search missed the snap beans table and the model once answered 75 minutes, the time for dry beans in sauce. The reranker fixed this case; the risk stays for words it has not seen.

## Next lessons (in order)

1. ~~**Test set**~~: done, see above.
2. ~~**Clean the text**~~: done. Removed 171 noise chunks, but the score barely moved (MRR 0.742 to 0.746).
3. ~~**Hybrid search**~~: done. Keyword search (BM25) plus vectors, merged by rank. It did not beat vectors alone on this set; see the score history.
4. ~~**Reranker**~~: done. Search 21/21, answers 22/22. The test set is now too easy to show the next gains, so write harder questions before more tuning.
4b. ~~**Harder tests**~~: done, 18 more cases, all pass. Next tests should be blind questions (written without reading the PDFs) and open-ended ones ("what goes in a 72-hour kit?"). Open-ended answers can't be checked by phrase matching, so they need an LLM judge.
5. **Tables:** pull tables out as rows, so "Quarts | 25 min | 11 lb" stays together.
6. **Query rewriting:** have the LLM expand "green beans" to "snap beans" before searching.
7. **Index the library at scale:** ~~only index new books instead of rebuilding~~ (done: vectors are cached per PDF), check old scans' text quality, and move to a vector database for the full library.
7b. **Read the corpus folder:** index the Corpus Picker's exported web pages. Spec in [docs/indexing.md](docs/indexing.md#next-the-corpus-folder).
8. **More sources:** Army first aid (FM 4-25.11) and the newer survival manual (ATP 3-50.21). The copies found online block scripts, so download them by hand.

## Sources

All free US government publications: US Army Survival Manual FM 21-76, FEMA *Are You Ready?* (2020), EPA *Emergency Disinfection of Drinking Water*, USDA *Complete Guide to Home Canning* (2015).

## License

The code is under the [Apache License 2.0](LICENSE). The guides and books it indexes are not part of this repo: `rag fetch` and `rag fetch-library` download them from their publishers.
