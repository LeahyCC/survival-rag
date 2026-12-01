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

Needs [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com) running. The chat model is set in `config.py` (default: the local Qwen 27B). Use another for one run with `$env:RAG_CHAT_MODEL = "qwen3.5:9b"`.

```powershell
ollama pull qwen3-embedding:0.6b
uv sync
uv run rag fetch     # download the PDFs listed in sources.toml
uv run rag ingest    # build the index
```

## Use

```powershell
uv run rag ask "how long do I boil water to make it safe"
uv run rag ask                      # chat loop
uv run rag search "snare traps"     # see what gets retrieved, no LLM
```

`rag search` is the main debugging tool. When an answer is bad, check whether the right chunks came back first.

## Test set

`evals/questions.toml` holds 22 questions. Each says which PDF page should come back and which facts the answer must contain. Every fact was checked against its page.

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

Both failures are search misses: "green beans" (USDA says snap beans) and "poison signs" (the list is on page 103, search goes elsewhere). Every time search found the page, the answer was right. So search is the part to improve, not the model.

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

## Where things live

| File | Job |
|---|---|
| `sources.toml` | the documents to download and index |
| `src/survival_rag/config.py` | models, chunk size, top k |
| `cleaning.py` | fix PDF text, drop running headers and contents lines |
| `chunking.py` | split text into overlapping chunks |
| `embeddings.py` | text to vectors through Ollama |
| `store.py` | save and search vectors (plain numpy) |
| `ingest.py` | PDFs to index |
| `ask.py` | retrieve, build the prompt, stream the answer |
| `server.py` | HTTP API for the web app, serves the PDFs and the built app |
| `evals/questions.toml` | the test set |
| `evals.py`, `scoring.py` | run the test set, score search and answers |
| `web/src/` | React app: `App.tsx` page, `api.ts` stream reader, `Sources.tsx` source cards |

## Add a document

Put a PDF in `data/raw/`, add a `[[source]]` entry in `sources.toml` (leave out `url`), then `uv run rag ingest`.

## Known limits

**Check the cited page for any number that matters** (canning times, pressures, doses). PDF tables come out as flat text and the model can misread them:

- `qwen3.5:9b` gave the pint time (20 min) for quart jars of green beans. USDA says 25.
- The 27B default gets 25, but still mixed up weighted-gauge pressure above 1,000 ft.
- Word mismatch: USDA says "snap beans", people say "green beans". When search misses the snap beans table, the model can grab a nearby one: once it answered 75 minutes, the time for dry beans in sauce.

## Next lessons (in order)

1. ~~**Test set**~~: done, see above.
2. ~~**Clean the text**~~: done. Removed 171 noise chunks, but the score barely moved (MRR 0.742 to 0.746).
3. **Tables:** pull tables out as rows, so "Quarts | 25 min | 11 lb" stays together.
4. **Hybrid search:** add keyword search (BM25) beside vectors, for exact terms like "FM 21-76" or "8.25%".
5. **Reranker:** fetch 30 chunks, let a second model pick the best 6.
6. **Query rewriting:** have the LLM expand "green beans" to "snap beans" before searching.
7. **More sources:** Army first aid (FM 4-25.11) and the newer survival manual (ATP 3-50.21). The copies found online block scripts, so download them by hand.

## Sources

All free US government publications: US Army Survival Manual FM 21-76, FEMA *Are You Ready?* (2020), EPA *Emergency Disinfection of Drinking Water*, USDA *Complete Guide to Home Canning* (2015).
