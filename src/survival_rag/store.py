"""The vector store: two files on disk.

  data/index/chunks.jsonl   one chunk of text per line, with its source and page
  data/index/vectors.npy    one vector per chunk, same order

Searching is one matrix multiply: score every chunk against the question, keep the best.
That is fast enough for tens of thousands of chunks. A vector database (LanceDB, Chroma)
does the same thing with an index that scales to millions; swap it in when this gets slow.
"""

import json
from dataclasses import asdict, dataclass

import numpy as np

from survival_rag import config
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
        # The keyword index is built on load (well under a second for ~1,200 chunks), not saved.
        self.keywords = BM25([c.text for c in self.chunks])

    def search(self, query: str, query_vector: np.ndarray, k: int, mode: str = config.SEARCH_MODE) -> list[Hit]:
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
        # Hit.score is always cosine similarity, so the "match" number means the same in every mode.
        return [Hit(self.chunks[i], float(similarity[i])) for i in order]


def _top(scores: np.ndarray, n: int) -> list[int]:
    return np.argsort(-scores)[:n].tolist()


def _keyword_ranking(scores: np.ndarray, n: int) -> list[int]:
    """Top chunks by BM25, leaving out chunks that share no word with the question."""
    return [i for i in _top(scores, n) if scores[i] > 0]
