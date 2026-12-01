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

CHUNKS_FILE = config.INDEX_DIR / "chunks.jsonl"
VECTORS_FILE = config.INDEX_DIR / "vectors.npy"


@dataclass(frozen=True)
class Chunk:
    source_file: str
    title: str
    page: int  # 1-based page in the PDF (not the number printed on the page)
    text: str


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

    def search(self, query_vector: np.ndarray, k: int) -> list[Hit]:
        scores = self.vectors @ query_vector
        best = np.argsort(scores)[::-1][:k]
        return [Hit(self.chunks[i], float(scores[i])) for i in best]
