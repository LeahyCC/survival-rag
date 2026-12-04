from pathlib import Path

import numpy as np

from survival_rag import embeddings, ingest


def test_vectors_are_reused_until_the_chunks_change(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(ingest, "CACHE_DIR", tmp_path)
    calls: list[list[str]] = []

    def fake_embed(texts: list[str]) -> np.ndarray:
        calls.append(texts)
        return np.ones((len(texts), 4), dtype=np.float32)

    monkeypatch.setattr(embeddings, "embed_documents", fake_embed)

    first, fresh = ingest.cached_vectors(["boil water", "for one minute"])
    assert fresh and first.shape == (2, 4)
    again, fresh = ingest.cached_vectors(["boil water", "for one minute"])
    assert not fresh and np.array_equal(first, again)
    _, fresh = ingest.cached_vectors(["boil water", "for three minutes"])  # edited text: embed again
    assert fresh
    assert len(calls) == 2
