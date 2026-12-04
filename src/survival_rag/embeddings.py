"""Turn text into vectors with a local Ollama embedding model."""

import time

import numpy as np
import ollama

from survival_rag import config

BATCH_SIZE = 32  # texts per Ollama call; bigger is faster until VRAM runs out

# On Windows, Ollama opens a new local connection for every text it embeds, and each closed
# connection holds its port for about 2 minutes. Embedding ~75,000 OCR chunks in one go ran out of
# ports ("lacked sufficient buffer space", 2026-12-03). Waiting lets the ports free up.
PORT_EXHAUSTED = ("lacked sufficient buffer space", "queue was full")
RETRY_WAIT_SECONDS = (30, 60, 120, 120)


def embed_documents(texts: list[str]) -> np.ndarray:
    """One row per text. Rows are unit length, so a dot product equals cosine similarity."""
    # Each batch becomes a float32 array at once: a list of Python floats takes ~7x the memory,
    # which matters at hundreds of thousands of chunks.
    batches = [_embed_batch(texts[start : start + BATCH_SIZE]) for start in range(0, len(texts), BATCH_SIZE)]
    return _normalize(np.vstack(batches))


def _embed_batch(texts: list[str]) -> np.ndarray:
    for wait in (*RETRY_WAIT_SECONDS, None):
        try:
            return np.array(ollama.embed(model=config.EMBED_MODEL, input=texts).embeddings, dtype=np.float32)
        except ollama.ResponseError as error:
            if wait is None or not any(marker in str(error) for marker in PORT_EXHAUSTED):
                raise
            print(f"  Ollama is out of ports, waiting {wait} s", flush=True)
            time.sleep(wait)
    raise AssertionError("unreachable")  # the loop either returns or raises


def embed_query(question: str) -> np.ndarray:
    vector = ollama.embed(model=config.EMBED_MODEL, input=config.QUERY_INSTRUCTION + question).embeddings[0]
    return _normalize(np.array([vector], dtype=np.float32))[0]


def _normalize(matrix: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.maximum(norms, 1e-12)
