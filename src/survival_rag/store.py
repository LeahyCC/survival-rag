"""The vector store: two files on disk.

  data/index/chunks.jsonl   one chunk of text per line, with its source and page
  data/index/vectors.npy    one vector per chunk, same order

Searching is one matrix multiply: score every chunk against the question, keep the best.
search_pages then hands back whole pages, rebuilt from their chunks, so an answer that sits
just past a chunk's edge still reaches the model.
That is still fast at a few hundred thousand chunks (tens of milliseconds). A vector database
(LanceDB, Chroma) does the same thing with an index that scales to millions; swap it in when
this gets slow or the vectors outgrow RAM.
"""

import json
from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from functools import cached_property

import numpy as np

from survival_rag import config
from survival_rag.chunking import join_chunks
from survival_rag.keyword import BM25, reciprocal_rank_fusion

CHUNKS_FILE = config.INDEX_DIR / "chunks.jsonl"
VECTORS_FILE = config.INDEX_DIR / "vectors.npy"


@dataclass(frozen=True)
class Chunk:
    source_file: str
    title: str
    page: int  # 1-based page in the PDF (not the number printed on the page)
    text: str
    year: int | None = None  # publication year of the source, if known


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float  # cosine similarity: 1.0 same meaning, around 0 unrelated


def save(chunks: list[Chunk], vectors: np.ndarray) -> None:
    if len(chunks) != len(vectors):
        raise ValueError("chunks and vectors must line up one to one")
    config.INDEX_DIR.mkdir(parents=True, exist_ok=True)
    with CHUNKS_FILE.open("w", encoding="utf-8") as f:
        for chunk in chunks:
            f.write(json.dumps(asdict(chunk), ensure_ascii=False) + "\n")
    np.save(VECTORS_FILE, vectors)


class Index:
    def __init__(self) -> None:
        if not CHUNKS_FILE.exists():
            raise SystemExit("No index yet. Run `rag fetch` then `rag ingest`.")
        with CHUNKS_FILE.open(encoding="utf-8") as f:
            self.chunks = [Chunk(**json.loads(line)) for line in f]
        self.vectors = np.load(VECTORS_FILE)
        # Chunk numbers of each page, in page order (chunks.jsonl keeps them in order).
        self.page_chunks: dict[tuple[str, int], list[int]] = defaultdict(list)
        for i, chunk in enumerate(self.chunks):
            self.page_chunks[(chunk.source_file, chunk.page)].append(i)
        # Chunk number by object identity: equal texts on two pages must not be confused.
        self._chunk_number = {id(chunk): i for i, chunk in enumerate(self.chunks)}

    @cached_property
    def keywords(self) -> BM25:
        # Built on first use, not on load: vector search (the default) never needs it, and on the
        # full library it takes minutes and gigabytes.
        return BM25([c.text for c in self.chunks])

    def search(self, query: str, query_vector: np.ndarray, k: int, mode: str = config.SEARCH_MODE) -> list[Hit]:
        order, similarity = self._ranking(query, query_vector, k, mode)
        # Hit.score is always cosine similarity, so the "match" number means the same in every mode.
        return [Hit(self.chunks[i], float(similarity[i])) for i in order]

    def search_pages(self, query: str, query_vector: np.ndarray, k: int, mode: str = config.SEARCH_MODE) -> list[Hit]:
        """The best k pages, each once. Pages average about 1.5 chunks, so 4k chunks fill k pages."""
        return self.as_pages(self.search(query, query_vector, k * 4, mode), k)

    def as_pages(self, hits: list[Hit], k: int) -> list[Hit]:
        """Turn ranked chunk hits into the first k distinct pages, each with its whole text.

        A page ranks where its best chunk ranks and keeps that chunk's score. Hits must hold this
        index's own Chunk objects (search() returns them), since that is how the chunk is found again.
        """
        pages: list[Hit] = []
        seen: set[tuple[str, int]] = set()
        for hit in hits:
            key = (hit.chunk.source_file, hit.chunk.page)
            if key in seen:
                continue
            seen.add(key)
            text = self.page_text(self._chunk_number[id(hit.chunk)])
            pages.append(Hit(replace(hit.chunk, text=text), hit.score))
            if len(pages) == k:
                break
        return pages

    def page_text(self, i: int, max_chars: int = config.PAGE_MAX_CHARS) -> str:
        """The whole page chunk i is on. A page over max_chars is cut to the chunks around chunk i."""
        siblings = self.page_chunks[(self.chunks[i].source_file, self.chunks[i].page)]
        texts = [self.chunks[j].text for j in siblings]
        text = join_chunks(texts, config.CHUNK_OVERLAP)
        if len(text) <= max_chars:
            return text
        # Grow a window outward from the chunk search found, one neighbour at a time, while it fits.
        lo = hi = siblings.index(i)
        while True:
            grown = False
            for new_lo, new_hi in ((lo - 1, hi), (lo, hi + 1)):
                if 0 <= new_lo and new_hi < len(texts) and len(join_chunks(texts[new_lo : new_hi + 1], config.CHUNK_OVERLAP)) <= max_chars:
                    lo, hi, grown = new_lo, new_hi, True
            if not grown:
                return join_chunks(texts[lo : hi + 1], config.CHUNK_OVERLAP)

    def _ranking(self, query: str, query_vector: np.ndarray, k: int, mode: str) -> tuple[list[int], np.ndarray]:
        """Chunk numbers of the top k for this mode, plus every chunk's cosine similarity."""
        similarity = self.vectors @ query_vector
        if mode == "vector":
            order = _top(similarity, k)
        elif mode == "keyword":
            order = _keyword_ranking(self.keywords.scores(query), k)
        elif mode == "hybrid":
            vector_ranking = _top(similarity, config.HYBRID_CANDIDATES)
            keyword_ranking = _keyword_ranking(self.keywords.scores(query), config.HYBRID_CANDIDATES)
            order = reciprocal_rank_fusion([vector_ranking, keyword_ranking])[:k]
        else:
            raise ValueError(f"Unknown search mode {mode!r}: use vector, keyword or hybrid")
        return order, similarity

def _top(scores: np.ndarray, n: int) -> list[int]:
    return np.argsort(-scores)[:n].tolist()


def _keyword_ranking(scores: np.ndarray, n: int) -> list[int]:
    """Top chunks by BM25, leaving out chunks that share no word with the question."""
    return [i for i in _top(scores, n) if scores[i] > 0]
