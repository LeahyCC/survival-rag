"""Build the index: PDF pages -> clean text -> chunks -> vectors -> data/index/.

Vectors are cached per document in data/index/cache/, keyed by the embedding model and the
exact chunk texts. A rerun (after a crash, or after adding a few PDFs) only embeds documents
whose chunks are new or changed. Changing the model, chunk size or cleaning changes the
texts, so the old cache files simply stop matching; delete the cache folder to reclaim space.
"""

import hashlib

import numpy as np
import pymupdf

from survival_rag import config, embeddings, store
from survival_rag.chunking import split_text
from survival_rag.cleaning import clean_text, find_running_headers, remove_noise_lines
from survival_rag.sources import Source, all_sources

# Pages with less text than this are covers, blank pages or full-page images.
MIN_PAGE_CHARS = 80
CACHE_DIR = config.INDEX_DIR / "cache"


def build_index() -> None:
    sources = all_sources()
    chunks: list[store.Chunk] = []
    vectors: list[np.ndarray] = []
    embedded_docs = 0
    for n, source in enumerate(sources, start=1):
        if not source.path.exists():
            print(f"  missing {source.file} (run `rag fetch`)")
            continue
        doc_chunks = chunk_document(source)
        if not doc_chunks:
            print(f"  [{n}/{len(sources)}]     0 chunks  {source.title}  (no text layer: a scan without OCR?)")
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
    # Running headers are found per document: each PDF repeats its own.
    headers = find_running_headers(pages)
    chunks = []
    for page_number, raw in enumerate(pages, start=1):
        # Chunks never cross a page, so every citation points at one exact page.
        text = remove_noise_lines(raw, headers)
        if len(text) < MIN_PAGE_CHARS:
            continue
        for piece in split_text(text, config.CHUNK_CHARS, config.CHUNK_OVERLAP):
            chunks.append(store.Chunk(source.file, source.title, page_number, piece, source.year))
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
