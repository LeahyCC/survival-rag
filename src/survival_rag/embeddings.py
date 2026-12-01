"""Turn text into vectors with a local Ollama embedding model."""

import numpy as np
import ollama

from survival_rag import config

BATCH_SIZE = 32  # texts per Ollama call; bigger is faster until VRAM runs out


def embed_documents(texts: list[str]) -> np.ndarray:
    """One row per text. Rows are unit length, so a dot product equals cosine similarity."""
    rows: list[list[float]] = []
    for start in range(0, len(texts), BATCH_SIZE):
        batch = texts[start : start + BATCH_SIZE]
        rows.extend(ollama.embed(model=config.EMBED_MODEL, input=batch).embeddings)
        print(f"\r  embedded {min(start + BATCH_SIZE, len(texts))}/{len(texts)}", end="", flush=True)
    print()
    return _normalize(np.array(rows, dtype=np.float32))


def embed_query(question: str) -> np.ndarray:
    vector = ollama.embed(model=config.EMBED_MODEL, input=config.QUERY_INSTRUCTION + question).embeddings[0]
    return _normalize(np.array([vector], dtype=np.float32))[0]


def _normalize(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.maximum(norms, 1e-12)
