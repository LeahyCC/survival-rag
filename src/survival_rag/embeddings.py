"""Turn text into vectors with a local Ollama embedding model."""

import numpy as np
import ollama

from survival_rag import config

BATCH_SIZE = 32  # texts per Ollama call; bigger is faster until VRAM runs out


def embed_documents(texts: list[str]) -> np.ndarray:
    """One row per text. Rows are unit length, so a dot product equals cosine similarity."""
    # Each batch becomes a float32 array at once: a list of Python floats takes ~7x the memory,
    # which matters at hundreds of thousands of chunks.
    batches = [
        np.array(ollama.embed(model=config.EMBED_MODEL, input=texts[start : start + BATCH_SIZE]).embeddings, dtype=np.float32)
        for start in range(0, len(texts), BATCH_SIZE)
    ]
    return _normalize(np.vstack(batches))


def embed_query(question: str) -> np.ndarray:
    vector = ollama.embed(model=config.EMBED_MODEL, input=config.QUERY_INSTRUCTION + question).embeddings[0]
    return _normalize(np.array([vector], dtype=np.float32))[0]


def _normalize(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.maximum(norms, 1e-12)
