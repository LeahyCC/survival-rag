"""Build the index: PDF pages -> clean text -> chunks -> vectors -> data/index/."""

import pymupdf

from survival_rag import config, embeddings, store
from survival_rag.chunking import split_text
from survival_rag.cleaning import clean_text, find_running_headers, remove_noise_lines
from survival_rag.sources import all_sources

# Pages with less text than this are covers, blank pages or full-page images.
MIN_PAGE_CHARS = 80


def build_index() -> None:
    chunks: list[store.Chunk] = []
    for source in all_sources():
        if not source.path.exists():
            print(f"  missing {source.file} (run `rag fetch`)")
            continue
        with pymupdf.open(source.path) as pdf:
            pages = [clean_text(page.get_text()) for page in pdf]
        # Running headers are found per document: each PDF repeats its own.
        headers = find_running_headers(pages)
        before = len(chunks)
        for page_number, raw in enumerate(pages, start=1):
            # Chunks never cross a page, so every citation points at one exact page.
            text = remove_noise_lines(raw, headers)
            if len(text) < MIN_PAGE_CHARS:
                continue
            for piece in split_text(text, config.CHUNK_CHARS, config.CHUNK_OVERLAP):
                chunks.append(store.Chunk(source.file, source.title, page_number, piece, source.year))
        print(f"  {len(chunks) - before:5} chunks  {source.title}  ({len(headers)} running headers removed)")

    if not chunks:
        raise SystemExit("Nothing to index. Run `rag fetch` first.")

    print(f"Embedding {len(chunks)} chunks with {config.EMBED_MODEL}...")
    vectors = embeddings.embed_documents([c.text for c in chunks])
    store.save(chunks, vectors)
    print(f"Saved index to {config.INDEX_DIR}")
