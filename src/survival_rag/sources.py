"""Every document the RAG can read: the curated list in sources.toml plus the survivorlibrary mirror."""

import tomllib
from dataclasses import dataclass
from pathlib import Path

import httpx

from survival_rag import config
from survival_rag.library import list_books


@dataclass(frozen=True)
class Source:
    file: str  # id used in citations and /pdf/ links, e.g. "survivorlibrary/canning/x-1917.pdf"
    title: str
    path: Path
    url: str | None = None
    year: int | None = None  # publication year, shown on citations so old advice is visible


LIBRARY_PREFIX = "survivorlibrary/"


def is_official_guide(file: str) -> bool:
    """True for the modern government guides in sources.toml, False for survivorlibrary books."""
    return not file.startswith(LIBRARY_PREFIX)


def load_sources() -> list[Source]:
    """The curated documents in sources.toml (modern government guides)."""
    data = tomllib.loads(config.SOURCES_FILE.read_text(encoding="utf-8"))
    return [
        Source(s["file"], s["title"], config.RAW_DIR / s["file"], s.get("url"), s.get("year"))
        for s in data["source"]
    ]


def all_sources(categories: tuple[str, ...] | None = config.INDEX_LIBRARY_CATEGORIES) -> list[Source]:
    """sources.toml plus the finished library categories chosen for indexing (None = all of them)."""
    library = [
        Source(f"{LIBRARY_PREFIX}{book.category}/{book.path.name}", book.title, book.path, year=book.year)
        for book in list_books()
        if (categories is None or book.category in categories)
        and f"{book.category}/{book.path.name}" not in config.LIBRARY_SKIP
    ]
    return load_sources() + library


def fetch_all(force: bool = False) -> None:
    """Download every source with a url. Skips files already on disk unless `force`."""
    config.RAW_DIR.mkdir(parents=True, exist_ok=True)
    with httpx.Client(follow_redirects=True, timeout=60, headers={"User-Agent": "survival-rag"}) as client:
        for source in load_sources():
            if source.url is None:
                continue
            if source.path.exists() and not force:
                print(f"  have  {source.file}")
                continue
            response = client.get(source.url)
            response.raise_for_status()
            # A site can answer 200 with an HTML error page. Check it really is a PDF.
            if not response.content.startswith(b"%PDF"):
                print(f"  SKIP  {source.file}: server did not send a PDF")
                continue
            source.path.write_bytes(response.content)
            print(f"  got   {source.file} ({len(response.content) // 1024} KB)")
