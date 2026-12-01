"""Build the index: PDF pages -> chunks -> vectors -> data/index/."""

import pymupdf

from survival_rag import config, embeddings, store
from survival_rag.chunking import clean_text, split_text
from survival_rag.sources import load_sources

# Pages with less text than this are covers, blank pages or full-page images.
MIN_PAGE_CHARS = 80


def build_index() -> None:
    chunks: list[store.Chunk] = []
    for source in load_sources():
        if not source.path.exists():
            print(f"  missing {source.file} (run `rag fetch`)")
            continue
        before = len(chunks)
        with pymupdf.open(source.path) as pdf:
            for page_number, page in enumerate(pdf, start=1):
                # Chunks never cross a page, so every citation points at one exact page.
                text = clean_text(page.get_text())
                if len(text) < MIN_PAGE_CHARS:
                    continue
                for piece in split_text(text, config.CHUNK_CHARS, config.CHUNK_OVERLAP):
                    chunks.append(store.Chunk(source.file, source.title, page_number, piece))
        print(f"  {len(chunks) - before:5} chunks  {source.title}")

    if not chunks:
        raise SystemExit("Nothing to index. Run `rag fetch` first.")

    print(f"Embedding {len(chunks)} chunks with {config.EMBED_MODEL}...")
    vectors = embeddings.embed_documents([c.text for c in chunks])
    store.save(chunks, vectors)
    print(f"Saved index to {config.INDEX_DIR}")
