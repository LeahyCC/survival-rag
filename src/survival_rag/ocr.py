"""OCR for scanned books (`rag ocr`), saved once so `rag ingest` never has to run it.

167 of the indexed library PDFs are photos of pages with no text layer, so ingest found 0 chunks
in them. Tesseract reads them through PyMuPDF. Measured 2026-12-03 on pancakes: 0.3 to 0.7 s a
page on one core, 38,925 pages in all.

The text goes to data/index/ocr/, one JSON list of page texts per book. Ingest uses it for any
book whose own text layer is empty. Delete the folder to OCR everything again.
"""

import hashlib
import json
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import pymupdf

from survival_rag import config
from survival_rag.sources import Source, all_sources

OCR_DIR = config.INDEX_DIR / "ocr"
# 300 dpi is Tesseract's recommended scan resolution; lower loses small print in old books.
OCR_DPI = 300
OCR_LANGUAGE = "eng"
# Pages per job: small enough that a 700-page book spreads across all cores.
PAGES_PER_JOB = 20


def cache_path(source: Source) -> Path:
    """Keyed by file, size and OCR settings, so a replaced PDF or a new setting reads again."""
    size = source.path.stat().st_size
    key = hashlib.sha256(f"{source.file}\0{size}\0{OCR_DPI}\0{OCR_LANGUAGE}".encode()).hexdigest()[:32]
    return OCR_DIR / f"{key}.json"


def cached_pages(source: Source) -> list[str] | None:
    """The saved OCR text of each page, or None if this book has not been read."""
    path = cache_path(source)
    if not path.exists():
        return None
    pages: list[str] = json.loads(path.read_text(encoding="utf-8"))
    return pages


def has_text_layer(path: Path) -> bool:
    with pymupdf.open(path) as pdf:
        return any(len(page.get_text().strip()) >= config.MIN_PAGE_CHARS for page in pdf)


def _read_pages(path: Path, start: int, stop: int) -> list[str]:
    """OCR pages start..stop-1. Runs in a worker process."""
    with pymupdf.open(path) as pdf:
        return [
            pdf[i].get_textpage_ocr(language=OCR_LANGUAGE, dpi=OCR_DPI, full=True, tessdata=str(config.TESSDATA_DIR)).extractText()
            for i in range(start, stop)
        ]


def run_ocr(workers: int = config.OCR_WORKERS) -> None:
    if not (config.TESSDATA_DIR / f"{OCR_LANGUAGE}.traineddata").exists():
        raise SystemExit(f"Tesseract language data not found in {config.TESSDATA_DIR}. Install Tesseract or set RAG_TESSDATA_DIR.")
    sources = [s for s in all_sources() if s.path.exists()]
    todo = [s for s in sources if cached_pages(s) is None and not has_text_layer(s.path)]
    if not todo:
        print("Nothing to OCR: every book has text or is already read.")
        return
    page_counts = {}
    for source in todo:
        with pymupdf.open(source.path) as pdf:
            page_counts[source.file] = len(pdf)
    total = sum(page_counts.values())
    print(f"OCR {len(todo)} scanned books, {total} pages, {workers} at a time")

    started = time.monotonic()
    done_pages = 0
    with ProcessPoolExecutor(workers) as pool:
        jobs = {
            pool.submit(_read_pages, s.path, start, min(start + PAGES_PER_JOB, page_counts[s.file])): (s, start)
            for s in todo
            for start in range(0, page_counts[s.file], PAGES_PER_JOB)
        }
        results: dict[str, dict[int, list[str]]] = {s.file: {} for s in todo}
        for job in as_completed(jobs):
            source, start = jobs[job]
            results[source.file][start] = job.result()
            done_pages += len(results[source.file][start])
            parts = results[source.file]
            if sum(len(p) for p in parts.values()) == page_counts[source.file]:
                # Book finished: save it now, so a crash or Ctrl+C keeps the books already read.
                pages = [text for _, part in sorted(parts.items()) for text in part]
                OCR_DIR.mkdir(parents=True, exist_ok=True)
                cache_path(source).write_text(json.dumps(pages, ensure_ascii=False), encoding="utf-8")
                elapsed = time.monotonic() - started
                print(f"  {done_pages}/{total} pages, {elapsed:.0f} s  {source.title}", flush=True)
    print(f"Done in {time.monotonic() - started:.0f} s. Run `rag ingest` to index them.")
