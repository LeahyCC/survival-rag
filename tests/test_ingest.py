import json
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


def _pdf(path: Path, page_texts: list[str]) -> Path:
    """A real PDF with one page per text (an empty text makes a page with no text layer)."""
    import pymupdf

    with pymupdf.open() as pdf:
        for text in page_texts:
            page = pdf.new_page()
            if text:
                page.insert_text((72, 72), text)
        pdf.save(path)
    return path


def test_a_scan_is_indexed_from_its_saved_ocr_text(tmp_path: Path, monkeypatch):
    from survival_rag import ocr
    from survival_rag.sources import Source

    monkeypatch.setattr(ocr, "OCR_DIR", tmp_path / "ocr")
    scan = Source("survivorlibrary/canning/scan.pdf", "Scan", _pdf(tmp_path / "scan.pdf", ["", ""]))
    assert ingest.chunk_document(scan) == []
    assert not ocr.has_text_layer(scan.path)

    page = "Copyright, 1917. Process pints of beans for three hours in a water bath canner, then cool."
    (tmp_path / "ocr").mkdir()
    ocr.cache_path(scan).write_text(json.dumps(["", page]), encoding="utf-8")
    chunks = ingest.chunk_document(scan)
    assert [(c.page, c.year) for c in chunks] == [(2, 1917)]
    assert "three hours" in chunks[0].text


def test_a_book_with_text_ignores_any_ocr_text(tmp_path: Path, monkeypatch):
    from survival_rag import ocr
    from survival_rag.sources import Source

    monkeypatch.setattr(ocr, "OCR_DIR", tmp_path / "ocr")
    text = "Boil water for one full minute to kill germs, then let it cool before drinking it."
    book = Source("survivorlibrary/water/book.pdf", "Book", _pdf(tmp_path / "book.pdf", [text]))
    (tmp_path / "ocr").mkdir()
    ocr.cache_path(book).write_text(json.dumps(["something else entirely, read by OCR from the page image"]), encoding="utf-8")
    assert ocr.has_text_layer(book.path)
    assert "one full minute" in ingest.chunk_document(book)[0].text
