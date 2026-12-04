"""Build the index: PDF pages -> clean text -> chunks -> vectors -> data/index/.

Vectors are cached per document in data/index/cache/, keyed by the embedding model and the
exact chunk texts. A rerun (after a crash, or after adding a few PDFs) only embeds documents
whose chunks are new or changed. Changing the model, chunk size or cleaning changes the
texts, so the old cache files simply stop matching; delete the cache folder to reclaim space.
"""

import hashlib
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pymupdf

from survival_rag import config, embeddings, ocr, store
from survival_rag.chunking import split_text
from survival_rag.cleaning import clean_text, find_running_headers, remove_noise_lines
from survival_rag.library import year_from_copyright
from survival_rag.sources import Source, all_sources

CACHE_DIR = config.INDEX_DIR / "cache"
# The copyright page sits in the first few pages, after the cover and title page.
YEAR_SEARCH_PAGES = 8


def build_index(workers: int = config.WORKERS) -> None:
    sources = all_sources()
    for source in sources:
        if not source.path.exists():
            print(f"  missing {source.file} (run `rag fetch`)")
    sources = [s for s in sources if s.path.exists()]
    chunks: list[store.Chunk] = []
    vectors: list[np.ndarray] = []
    embedded_docs = 0
    # Reading PDFs was 90% of a rebuild with nothing new to embed (178 of 196 s on 813 books,
    # measured 2026-12-04), all on one core. Worker processes now read and chunk the books while
    # this one embeds them. pool.map hands results back in order, so chunks.jsonl comes out the same.
    with ProcessPoolExecutor(workers) as pool:
        for n, (source, doc_chunks) in enumerate(zip(sources, pool.map(chunk_document, sources)), start=1):
            if not doc_chunks:
                print(f"  [{n}/{len(sources)}]     0 chunks  {source.title}  (no text layer: run `rag ocr`, then ingest again)")
                continue
            doc_vectors, fresh = cached_vectors([c.text for c in doc_chunks])
            embedded_docs += fresh
            chunks.extend(doc_chunks)
            vectors.append(doc_vectors)
            note = "embedded" if fresh else "cached"
            print(f"  [{n}/{len(sources)}] {len(doc_chunks):5} chunks  {source.title}  ({note})", flush=True)

    if not chunks:
        raise SystemExit("Nothing to index. Run `rag fetch` first.")
    store.save(chunks, np.concatenate(vectors))
    print(f"Saved {len(chunks)} chunks to {config.INDEX_DIR} ({embedded_docs} documents embedded, the rest cached)")


def chunk_document(source: Source) -> list[store.Chunk]:
    with pymupdf.open(source.path) as pdf:
        pages = [clean_text(page.get_text()) for page in pdf]
    if not any(len(page) >= config.MIN_PAGE_CHARS for page in pages):
        # A scan with no text layer: use the text `rag ocr` read from the page images, if any.
        pages = [clean_text(text) for text in ocr.cached_pages(source) or pages]
    # 228 library books have no year in their file name. A copyright line near the front fixes 26.
    year = source.year or year_from_copyright("\n".join(pages[:YEAR_SEARCH_PAGES]))
    # Running headers are found per document: each PDF repeats its own.
    headers = find_running_headers(pages)
    chunks = []
    for page_number, raw in enumerate(pages, start=1):
        # Chunks never cross a page, so every citation points at one exact page.
        text = remove_noise_lines(raw, headers)
        if len(text) < config.MIN_PAGE_CHARS:
            continue
        for piece in split_text(text, config.CHUNK_CHARS, config.CHUNK_OVERLAP):
            chunks.append(store.Chunk(source.file, source.title, page_number, piece, year))
    return chunks


def cached_vectors(texts: list[str]) -> tuple[np.ndarray, bool]:
    """Vectors for one document's chunks, from the cache when possible. Returns (vectors, freshly_embedded)."""
    key = hashlib.sha256("\0".join([config.EMBED_MODEL, *texts]).encode("utf-8")).hexdigest()[:32]
    path = CACHE_DIR / f"{key}.npy"
    if path.exists():
        return np.load(path), False
    vectors = embeddings.embed_documents(texts)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    np.save(path, vectors)
    return vectors, True
