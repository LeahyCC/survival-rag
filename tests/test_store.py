import numpy as np
import pytest

from survival_rag import config, store
from survival_rag.store import Chunk, Index


@pytest.fixture
def index(tmp_path, monkeypatch):
    """A tiny saved index: page 1 has two chunks (the second repeats the first's tail), page 2 has one."""
    monkeypatch.setattr(config, "INDEX_DIR", tmp_path)
    monkeypatch.setattr(store, "CHUNKS_FILE", tmp_path / "chunks.jsonl")
    monkeypatch.setattr(store, "VECTORS_FILE", tmp_path / "vectors.npy")
    monkeypatch.setattr(config, "CHUNK_OVERLAP", 30)  # longer than the repeated tail, as split_text makes it
    chunks = [
        Chunk("fema.pdf", "FEMA", 1, "Insurance advice.\n\nTurn around, don't drown."),
        Chunk("fema.pdf", "FEMA", 1, "Turn around, don't drown.\n\nSix inches of water can knock you down."),
        Chunk("fema.pdf", "FEMA", 2, "Hurricanes."),
    ]
    vectors = np.array([[1.0, 0.0], [0.9, 0.1], [0.0, 1.0]], dtype=np.float32)
    store.save(chunks, vectors)
    return Index()


def test_search_pages_returns_each_page_once_with_its_whole_text(index):
    hits = index.search_pages("flood", np.array([1.0, 0.0], dtype=np.float32), k=2, mode="vector")
    assert [(h.chunk.source_file, h.chunk.page) for h in hits] == [("fema.pdf", 1), ("fema.pdf", 2)]
    # The best chunk was the first one, but the page text includes the line from the second.
    assert hits[0].chunk.text == "Insurance advice.\n\nTurn around, don't drown.\n\nSix inches of water can knock you down."
    assert hits[0].score == pytest.approx(1.0)


def test_a_long_page_is_cut_to_the_chunks_around_the_hit(index):
    text = index.page_text(1, max_chars=70)
    assert "Six inches" in text  # the chunk search found is always kept
    assert len(text) <= 70
