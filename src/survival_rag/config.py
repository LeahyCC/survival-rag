"""Every knob in one place. Change a model or chunk size here, then re-run `rag ingest`."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCES_FILE = ROOT / "sources.toml"
RAW_DIR = ROOT / "data" / "raw"  # downloaded PDFs
INDEX_DIR = ROOT / "data" / "index"  # chunks + vectors built by `rag ingest`

# survivorlibrary.com mirror (~11,500 PDFs, ~183 GB), filled by `rag fetch-library`.
# It lives on the bulk drive, not in the Git folder (see the drive layout notes).
# Drive letters have moved before, so override with RAG_LIBRARY_DIR if M: changes.
LIBRARY_DIR = Path(os.environ.get("RAG_LIBRARY_DIR", r"M:\AI\Bots\survival-rag\survivorlibrary"))

# Which downloaded library categories `rag ingest` indexes. Everything gets downloaded, but most of
# the library is not survival (radio magazines, law, architecture), and indexing all ~11,500 books
# would take ~35 hours and outgrow the numpy store. Set RAG_LIBRARY_CATEGORIES=all to index everything,
# or a comma list like "canning,fishing".
CORE_LIBRARY_CATEGORIES = (
    "survival_individual", "shelter", "canning", "food", "butchering", "trapping_hunting", "fishing",
    "mushrooms", "medical_emergency", "medical_courses_us_army", "nbc", "sanitation", "soap",
    "poultry", "livestock_rabbits_and_cavies", "cheese_and_butter",
)  # fmt: skip
# Library books that are older editions of a curated source. Indexed, they took 2 of the 6 result
# slots with the same text and no year, so the "newest source wins" rule couldn't pick the curated
# one. Found by shared 8-word runs: 30-38% of each book's text appears in sources.toml documents.
LIBRARY_SKIP = (
    "survival_individual/fm_21-76-us-army-survival-manual.pdf",  # FM 21-76
    "canning/complete-guide-to-home-canning-nutrition.pdf",  # USDA guide, older edition
    "canning/canning-principles.pdf",  # USDA guide part 1
    "canning/preparing-and-canning-fermented-food-and-pickled-vegetables-.pdf",  # USDA guide part 6
    # Found by `rag twins` on 2026-12-03:
    "survival_individual/cold-weather-survival.pdf",  # FM 21-76's cold weather chapter, 94% shared
    "canning/usda-utah-can-guide-05.pdf",  # USDA guide part 5, older edition, 60% shared
)
_library_env = os.environ.get("RAG_LIBRARY_CATEGORIES", "")
INDEX_LIBRARY_CATEGORIES: tuple[str, ...] | None = (
    None if _library_env == "all"  # None = every downloaded category
    else tuple(c.strip() for c in _library_env.split(",") if c.strip()) or CORE_LIBRARY_CATEGORIES
)

# OCR for scanned books (`rag ocr`, see ocr.py). Tesseract is a program, installed on C: by winget.
TESSDATA_DIR = Path(os.environ.get("RAG_TESSDATA_DIR", r"C:\Program Files\Tesseract-OCR\tessdata"))

# Processes for CPU work: OCR, and reading PDFs in `rag ingest`. One per core, leaving a few for
# the desktop and Ollama.
WORKERS = max(1, (os.cpu_count() or 2) - 4)

# Pages with less text than this are covers, blank pages or full-page images (ingest and OCR).
MIN_PAGE_CHARS = 80

# Embedding model: turns text into a list of numbers (a "vector").
# Texts that mean similar things get vectors that point the same way.
# If you change this, you must re-run `rag ingest`: vectors from two models don't mix.
EMBED_MODEL = "qwen3-embedding:0.6b"

# Chat model: writes the final answer from the chunks we hand it.
# The 9B model misread the USDA canning tables (gave the pint time for quarts).
# The 27B model reads them correctly and still fits on one GPU, so it is the default.
# Override for one run with the RAG_CHAT_MODEL environment variable.
CHAT_MODEL = os.environ.get("RAG_CHAT_MODEL", "qwen3.8-27b-official-17gb-ctx64k:q4_K_M")

# Chunk size in characters (about 4 characters per token, so ~250 tokens).
# Too big: one chunk covers many topics and its vector gets blurry.
# Too small: a chunk loses the context that makes it useful.
CHUNK_CHARS = 1000

# Each chunk repeats the last N characters of the one before it,
# so a sentence cut at a boundary still appears whole in one chunk.
CHUNK_OVERLAP = 150

# How many chunks to hand the chat model per question.
TOP_K = 6

# How chunks are found: "vector" (meaning), "keyword" (BM25, exact words) or "hybrid" (both, merged).
# Vector is the default because it scored best on the test set (2026-11-30):
#   vector MRR 0.746, hybrid 0.617, keyword 0.601. Giving keyword less weight in the merge
#   never beat vector alone either. Keyword search helps with exact codes and names,
#   and these questions are everyday words. See the README score history.
# Override for one run with RAG_SEARCH, e.g. to compare modes with `rag eval --search-only`.
SEARCH_MODE = os.environ.get("RAG_SEARCH", "vector")

# In hybrid mode, how many top results from each search go into the merge.
HYBRID_CANDIDATES = 30

# Search and the reranker work on chunks, but the answer model gets whole pages (each page once).
# Why: a chunk can end just before the answer. FEMA's "six inches of moving water" closes a chunk
# about insurance, so search found the next chunk on the page and the model never saw the line.
# Pages are 1,600 characters at the median and under 5,000 for 99% of them. The 265 longer pages
# are cut to the chunks around the one search found.
PAGE_MAX_CHARS = 6000

# Rerank: fetch RERANK_CANDIDATES chunks, have RERANK_MODEL rate each one, keep the best TOP_K pages.
# Turn off for one run with RAG_RERANK=0 to compare.
RERANK = os.environ.get("RAG_RERANK", "1") != "0"
RERANK_CANDIDATES = int(os.environ.get("RAG_RERANK_CANDIDATES", "30"))
RERANK_MODEL = os.environ.get("RAG_RERANK_MODEL", "qwen3.5:9b")  # an Ollama chat model, see rerank.py

# Qwen3-Embedding is trained to see an instruction before a *query*, but not before documents.
# Leaving this off still works, just a little worse. See the model card.
QUERY_INSTRUCTION = (
    "Instruct: Given a survival or preparedness question, "
    "retrieve passages from field manuals and guides that answer it\nQuery: "
)

# --- Corpus Picker crawler (src/survival_rag/picker/) ---
# One User-Agent for every polite fetch. No name or email in it, on purpose.
USER_AGENT = "survival-rag (personal offline archive)"
# robots.txt rules are matched on the short product token, not the whole string.
ROBOTS_TOKEN = "survival-rag"

# Biggest page body we keep. A bigger one is skipped, not truncated, so we never stage half a page.
PICKER_MAX_BODY_BYTES = 5 * 1024 * 1024

# A 200 HTML page smaller than this is almost always a block or interstitial page, so it stops the crawl.
PICKER_MIN_HTML_BYTES = 512

# Random pause (seconds) between requests to one host. A robots.txt Crawl-delay above
# PICKER_CRAWL_DELAY_FLOOR overrides it, because the site asked for more.
PICKER_DELAY_SECONDS = (1.0, 2.0)
PICKER_CRAWL_DELAY_FLOOR = 2.0

# Retries only for connection errors, timeouts and 500/502/504. The waits are long on purpose:
# a struggling server needs room, so we never hammer it.
PICKER_RETRY_STATUSES = (500, 502, 504)
PICKER_RETRY_BACKOFF_SECONDS = (5.0, 15.0)

PICKER_MAX_REDIRECTS = 5
PICKER_TIMEOUT_SECONDS = 30.0

# Defaults for `rag picker-crawl`.
PICKER_MAX_PAGES = 25
PICKER_MAX_DEPTH = 2

# The Corpus Picker staging database (`picker.db`) lives in this folder: crawled pages, their cleaned
# text and the approve/reject marks. It sits on the bulk drive, not in the Git folder, so scraped text
# never ends up in a commit. Drive letters have moved before, so override with RAG_PICKER_STAGING_DIR
# if M: changes. Deleting picker.db undoes staging completely; nothing else reads it yet.
PICKER_STAGING_DIR = Path(os.environ.get("RAG_PICKER_STAGING_DIR", r"M:\AI\Bots\survival-rag\staging"))

# The corpus folder: the approved pages the picker exports, as markdown files with front matter. It
# sits on the bulk drive, outside Git, like the staging folder, so exported text never ends up in a
# commit. Drive letters have moved before, so override with RAG_PICKER_CORPUS_DIR if M: changes. Only
# picker/export.py uses this: crawling and staging never touch the corpus. `rag ingest` does not read it
# yet. Deleting this folder and picker.db undoes everything.
PICKER_CORPUS_DIR = Path(os.environ.get("RAG_PICKER_CORPUS_DIR", r"M:\AI\Bots\survival-rag\corpus"))

# Per-site tag defaults for the picker (host, topics, license, safety tags), a TOML file at the repo root
# like sources.toml. Read by picker/tags.py when a page is staged for the first time.
PICKER_PRESETS_FILE = ROOT / "picker_presets.toml"

# Two staged pages count as near duplicates when their 5-word shingles overlap this much (Jaccard).
# One changed word spoils 5 of a page's shingles, so on a 100 word page 0.9 still allows about one
# edit in a hundred words: the same page with a new date, counter or banner line. Lower and pages
# that only share a topic and boilerplate start to match. A starting point, not tuned on real crawls.
PICKER_NEAR_DUPLICATE_THRESHOLD = 0.9

# --- Corpus Picker web UI (`rag picker`) ---
# Port 8000 is `rag serve`, so the picker takes the next one.
PICKER_PORT = 8001

# Limits on what the web form may ask a crawl to do. The crawler waits 1 to 2 seconds between requests,
# so 500 pages is already about 15 minutes of someone else's server; a typo like 50000 would be hours
# of load and a staging database full of pages nobody will read. Depth 5 reaches almost every page of
# a small site, and each further level multiplies the pages found, which only widens the crawl to
# unrelated parts of the site. Raise them here on purpose, not by accident in a form field.
PICKER_MAX_PAGES_LIMIT = 500
PICKER_MAX_DEPTH_LIMIT = 5

# The pages table shows this many rows at a time. The cap stops a single request from loading the
# whole staging table (and "select all" from then touching thousands of rows) by accident.
PICKER_PAGE_SIZE = 50
PICKER_PAGE_SIZE_MAX = 200
