# Improvement plan: after the library index

The index grew from 11 guides to 815 books (246,062 chunks). Answers fell from 40/40 to 34/40. This plan fixes the causes in order: first the test, then search, then the data, then speed.

```
 0  fair test   ──►  1  search fixes  ──►  2  data quality  ──►  3  speed
    (so later        (one change at        (OCR, years,          (caches,
     scores mean      a time, scored)       symbols)              bigger model)
     something)
```

Every step is held to the same proof:

- `uv run --no-sync rag eval`: no case that passes today may fail. Report search, MRR, answers and seconds before and after.
- `uv run --no-sync pytest -q` passes (416 on 2026-12-03).
- A test case changes only when a quoted PDF page backs the change.

## What the evidence shows

Measured 2026-12-02 on the live index. Scripts are in the session scratchpad.

| # | Issue | What I found |
|---|---|---|
| 1 | Flood answer failed | Root cause is the chunk border, not the model. The "six inches" line is the last line of a chunk that is mostly about insurance. Search found the *next* chunk on the same page, so the model never saw the line. The reranker scored that chunk 5 of 10. |
| 2 | Reranker too blunt | It gives whole numbers 0 to 10, so most candidates tie. Hypothermia had 11 passages at 10. Flood had 16 at 5. Ties fall back to vector order. |
| 3 | Right page never reaches the reranker | 3 of 36 expected pages rank past the 30 candidates: green beans 36, frostbite 48, hypothermia 88. |
| 4 | Same page twice | The top 30 holds 19 to 29 distinct pages, so 1 to 11 slots repeat a page. |
| 5 | Old and undated books | 32% of chunks (208 books) have no year, so "newest wins" can't choose. 1850 to 1925 books are 57% of all chunks. |
| 6 | Scans with no text | 167 of 815 PDFs (20%) gave 0 chunks. They add nothing until OCR. |
| 7 | "Broken characters" | **False alarm.** 0 chunks contain U+FFFD. My terminal showed em dashes as `�`. The real problem is small: about 790 symbol-font characters in 15 books, such as U+F0B0 (a degree sign) and U+F0B7 (a bullet). |
| 8 | Test noise | The answer model runs at temperature 1, so the same question can pass one run and fail the next. |
| 9 | Test set out of date | Hypothermia wants 97°F (FM 21-76); modern books say 95°F. Snakebite and frostbite are right in other words. Rifle caliber and Mylar rice are now covered, so "refuse" is wrong. |

Timing per question: search 0.04 s, rerank 2.5 s (30 calls to the 9B model), answer 1 to 3 s. Index load 1.5 s, 1 GB of RAM. A full eval takes 5 minutes. The PC has two RTX 5090s (32 GB each).

## Phase 0: make the test fair

Do this first. Otherwise a search change that helps can look like a loss.

**Done 2026-12-02.** Two identical runs at temperature 1 scored 34/40 and 32/40. At temperature 0, two runs matched exactly. `expect` now lists about 110 pages instead of 40, found by pooling and read by hand. Rifle caliber was removed rather than converted: the hunting books give opinions, not one fact to check. The refusal check now accepts an adverb ("do not specifically mention").

**Phase 1 starts from:** search 45/47, MRR 0.733, answers 49/51. The 2 failures are green beans (right page ranked 36th, so step 1.2) and flood (chunk border, so step 1.1).

| Step | Change | Proof |
|---|---|---|
| 0.1 | Answers at `temperature: 0` in `ask.answer` | Run the eval twice before and after. The two "after" runs should match. |
| 0.2 | `expect` takes every page that holds the fact, not one. Pool the top pages from the current runs, read each, and add the ones that state the fact. | Search score credits any listed page. |
| 0.3 | Fix the 5 stale cases, each with a quoted page: hypothermia accepts 95°F; snakebite and frostbite get the library wording; rifle and Mylar become answer cases, plus 2 new refuse cases on topics truly absent. | Each change has a page cited in a comment. |
| 0.4 | Write 10 new cases answered only by library books, **before** any search change. | Fixes in phase 1 can fail on questions they weren't tuned for. |

Later: score answers with an LLM judge against a reference answer (the RAGAS idea), using a different model from the one answering. Phrase matching is fine at 50 cases.

## Phase 1: search (one change at a time)

**1.4 done 2026-12-03: official guides win ties.** A tie-break, not a boost: with the judge's whole-number scores, a sources.toml guide goes ahead of a library book on equal scores (`rerank.py`). Answers 51/51, MRR 0.737 to 0.862, flood's page 6th to 2nd, library questions unchanged. The MRR gain is inflated: most original questions were written from the guides. The tier label in each source header ("current official guide", "old book", "undated book") scored 50/51, so it was dropped. Qwen with a guide boost scored 49/51 (+0.1) and 50/51 (+0.2): it fixed string beans but lost green beans. **Phase 1 ends here, and the Qwen reranker never beat the judge, so it and PyTorch were removed the same day.**

**1.3 done 2026-12-03: no change.** Pages were already sent best first. Replaying saved reranker scores: 6 pages 51/51, 4 pages 49/51, 10 pages 50/51, a judge cutoff at 6 of 10 50/51, a Qwen cutoff at 0.5 49/51, best page last 50/51, best at both ends 50/51. A cutoff can't work while the reranker scores flood's right page 5 of 10 (0.09 with Qwen). The 10-page and reordered runs lost only the fragile 1,200 m boiling case, so they are no better rather than proven worse. The Qwen reranker's continuous scores were the reason to keep it for 1.3, and they didn't help, so 1.4 is now its only remaining reason.

**1.2 done 2026-12-03: not adopted, kept as an option.** Qwen3-Reranker-4B (transformers, not sentence-transformers: the model card's own code, one less layer) scored 50/51 at both 30 and 100 candidates, against 51/51 for the 9B judge. It is 3 times faster at 30 (0.9 s vs 2.6 s a question). The case it loses is string beans: it ranks a dry beans chunk first. 100 candidates got green beans' page into the pool but not into the top 6, and cost 2.9 s. Scoring whole pages or adding the book title did not help. Two things learned: Ollama puts the answer model on GPU 1, so the reranker runs on GPU 0 (sharing GPU 1 slowed answers from 4.5 s to 6 s), and pooling had missed 6 right pages worded differently, now added. Keep it for 1.3 and 1.4: a cutoff needs its 0 to 1 scores, and source tiers may fix string beans. Decide after 1.4 whether to switch or delete it and PyTorch.

**1.1 done 2026-12-02: 51/51.** Not as planned: reranking whole pages lost 2 right pages (the 9B judge marks down a long page about many things), so the reranker still scores chunks and only the top pages are sent whole. Eval time went from 351 s to 408 s. Green beans now passes from another page, but its expected page is still outside the top 30, which is step 1.2's job.

| Step | Change | Why, with source | Cost |
|---|---|---|---|
| 1.1 | **Send whole pages.** Merge hits by (file, page) and send the full page once. | Fixes flood and the repeated pages. This is "small to big" retrieval ([LlamaIndex auto-merging](https://developers.llamaindex.ai/python/examples/retrievers/auto_merging_retriever/)). Our chunks never cross a page, so the page is the natural parent. | A page is 2 chunks (median), 4 at p90. Raise `num_ctx` from 8,192 to 16,384. |
| 1.2 | **A real reranker.** Qwen3-Reranker-4B scores (question, page) pairs. Raise candidates from 30 to 100. | Model card: 69.8 on MTEB-R vs 57.0 for bge-reranker-v2-m3 ([Qwen3-Reranker](https://huggingface.co/Qwen/Qwen3-Reranker-0.6B)). Scores are continuous, so no ties. 100 candidates catches the ranks of 36, 48 and 88. | Ollama has no rerank endpoint. Needs PyTorch and sentence-transformers (about 3 GB) or a llama.cpp server. Runs on the second GPU. Latency not measured yet. |
| 1.3 | **Cutoff, best first.** Keep pages above a score cutoff, at most 6. Best page first. Try 4, 6 and 10. | Near-topic noise hurts answers more than unrelated text ([Chroma, Context Rot](https://www.trychroma.com/research/context-rot); [Jin et al.](https://arxiv.org/abs/2410.05983)). | None |
| 1.4 | **Source tiers.** Each passage header shows a tier: modern guide, dated book, or undated book. Modern guides get a small boost. | No paper sets a standard. This is common practice, so measure it. It targets 1917 canning pages beating USDA. | None |

Skipped for now: query rewriting and HyDE. In [Wang et al.](https://arxiv.org/html/2407.01219), rewriting lowered scores and HyDE took 11.7 s per question.

## Phase 2: data quality

**2.1, 2.3 and 2.4 done 2026-12-03. Still 51/51, MRR 0.862.** 2.2 waits for 3.2, as planned.

- **2.3 years:** 228 indexed books had no year in their file name. A copyright line on the first 8 pages dates 26 of them, each checked by hand. Other years on those pages are noise (books cite history, scans carry download dates), so they are ignored. The other 202 stay "year unknown".
- **2.4 twins:** `rag twins` found 2 twins the first check missed: FM 21-76's cold weather chapter (94% shared) and an older USDA guide part 5 (60%). Both are now in `LIBRARY_SKIP`, and their pages are out of the test.
- **2.1 OCR:** Tesseract 5.4 through PyMuPDF at 300 dpi, as its own command (`rag ocr`) that saves the text, so ingest never runs it. All 167 scans, 38,925 pages, in 18 minutes on 28 cores. That added 82,843 chunks (328,825 in all). About 4.5% of OCR words are junk, and tables come out scrambled. The scans are mostly 1850 to 1920 books. OCR pages reach 17 of the 51 questions without costing an answer. The test can't show a gain, since no question needs a scan to answer.
- **Found along the way:** embedding 75,000 chunks at once ran Windows out of ports (Ollama opens a connection per text). `embeddings.py` now waits and retries. A full ingest with nothing to embed was slow, mostly PDF reading: that is 3.1's target.

| Step | Change | Cost |
|---|---|---|
| 2.1 | **OCR the 167 scans** (Tesseract through PyMuPDF). Time 5 books first to estimate the rest. | Install Tesseract (a program, so on `C:`). Probably hours of CPU. |
| 2.2 | **Clean symbols** in `cleaning.py`: map symbol-font characters (U+F0B0 to °, U+F0B7 to •) and apply NFKC so ligatures like "ﬁ" become "fi". | Changes chunk text, so everything is embedded again. Do it together with 3.2. |
| 2.3 | **Find years** for the 208 undated books: look for "copyright 19xx" or a year on the first pages. The PDF's own date is the scan date, so it's useless. Report coverage. | Small |
| 2.4 | **Twin check as a command** (`rag twins`): the 8-word overlap test from docs/indexing.md, so new mirrors get checked the same way. | Small |

## Phase 3: speed and scale

| Step | Change | Cost |
|---|---|---|
| 3.1 | ~~Cache page text~~ **Done 2026-12-04, differently:** read PDFs on all cores instead. See below. | None |
| 3.2 | **Bigger embedding model**, qwen3-embedding 4B: MTEB retrieval 68.5 vs 61.8 for 0.6B ([model card](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B)). Put a title and year header in front of each chunk at the same time, so we only embed once. | Embeds all 329k chunks again: hours. Decide after phase 1. |
| 3.3 | int8 vectors or LanceDB: not yet. Brute force is exact and takes 40 ms at 250k. Revisit past about 1 to 2 million chunks (int8 is near lossless, 4x smaller: [HF blog](https://huggingface.co/blog/embedding-quantization)). | None now |

**3.1 done 2026-12-04.** A profile of a rebuild with nothing to embed: 196 s, of which 178 s was reading and cleaning PDFs on one core. (The earlier "9 minutes" was a slower run, probably with the PDFs not yet in memory.) Worker processes now read the books while the main process embeds them, in the same order. A rebuild takes **34 s**, and `chunks.jsonl` and `vectors.npy` come out byte for byte the same, so the score can't change. A page-text cache would have saved less: it only helps a rebuild, and the 7 GB of PDFs read in well under a minute anyway. Cleaning also skips its per-line header check for books with no running headers.

## Decisions needed

1. ~~PyTorch for the reranker (1.2)?~~ Installed and removed 2026-12-03: the reranker never beat the judge.
2. ~~Tesseract for OCR (2.1)?~~ Installed 2026-12-03 (5.4.0, winget). All 167 scans are read.
3. **Re-embed with the 4B model (3.2)?** Hours of GPU time. Decide once phase 1 is scored.

## Not in this plan

Indexing more categories, a new chat model, web UI changes, and reading the Corpus Picker folder ([indexing.md](indexing.md#next-the-corpus-folder)).
