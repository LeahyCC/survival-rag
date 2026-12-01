"""Read sources.toml and download the PDFs it lists."""

import tomllib
from dataclasses import dataclass
from pathlib import Path

import httpx

from survival_rag import config


@dataclass(frozen=True)
class Source:
    file: str
    title: str
    url: str | None

    @property
    def path(self) -> Path:
        return config.RAW_DIR / self.file


def load_sources() -> list[Source]:
    data = tomllib.loads(config.SOURCES_FILE.read_text(encoding="utf-8"))
    return [Source(s["file"], s["title"], s.get("url")) for s in data["source"]]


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
