from pathlib import Path

from survival_rag import config, sources
from survival_rag.library import LibraryBook


def test_skipped_library_twins_are_not_indexed(monkeypatch):
    books = [
        LibraryBook(Path("a.pdf"), "canning", "A", None),
        LibraryBook(Path("twin.pdf"), "canning", "Twin", None),
    ]
    monkeypatch.setattr(sources, "list_books", lambda: books)
    monkeypatch.setattr(sources, "load_sources", lambda: [])
    monkeypatch.setattr(config, "LIBRARY_SKIP", ("canning/twin.pdf",))

    assert [s.file for s in sources.all_sources(None)] == ["survivorlibrary/canning/a.pdf"]
