"""Find library books that are copies of an official guide (`rag twins`).

A mirror can hold an older edition of a guide we already have. Both get indexed, the copy takes
result slots with the same text, and it often has no year, so "newest source wins" can't choose.
Survivor Library had 4 (FM 21-76 and three parts of the USDA canning guide), now in
config.LIBRARY_SKIP.

The test: split each book into runs of 8 words and count how many also appear in an official
guide. On 2026-12-02 the 4 real twins shared 30-38% of their runs, every other book under 25%,
and almost all under 5%.
"""

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from survival_rag import store
from survival_rag.sources import is_official_guide

SHINGLE_WORDS = 8
TWIN_SHARE = 0.25  # between the twins' 30% and everything else's under 25%


@dataclass(frozen=True)
class Overlap:
    file: str
    share: float  # fraction of the book's 8-word runs that also appear in an official guide


def shingles(text: str, n: int = SHINGLE_WORDS) -> set[str]:
    """Every run of n words, lowercased, punctuation dropped."""
    words = re.findall(r"\w+", text.lower())
    return {" ".join(words[i : i + n]) for i in range(len(words) - n + 1)}


def overlaps(chunks: list[store.Chunk]) -> list[Overlap]:
    """Each library book's overlap with the official guides, highest first. Chunks must come grouped
    by book, as chunks.jsonl stores them, so only one book's runs are held at a time."""
    guides: set[str] = set()
    for chunk in chunks:
        if is_official_guide(chunk.source_file):
            guides |= shingles(chunk.text)
    results = []
    for file, runs in _books(c for c in chunks if not is_official_guide(c.source_file)):
        if runs:
            results.append(Overlap(file, len(runs & guides) / len(runs)))
    return sorted(results, key=lambda o: o.share, reverse=True)


def _books(chunks: Iterable[store.Chunk]) -> Iterator[tuple[str, set[str]]]:
    """(file, all its runs) per book, for consecutive chunks of the same book."""
    file, runs = "", set[str]()
    for chunk in chunks:
        if chunk.source_file != file:
            if file:
                yield file, runs
            file, runs = chunk.source_file, set()
        runs |= shingles(chunk.text)
    if file:
        yield file, runs


def load_chunks() -> list[store.Chunk]:
    """Chunks straight from chunks.jsonl, without loading the 1 GB of vectors."""
    if not store.CHUNKS_FILE.exists():
        raise SystemExit("No index yet. Run `rag ingest`.")
    with store.CHUNKS_FILE.open(encoding="utf-8") as f:
        return [store.Chunk(**json.loads(line)) for line in f]


def report(top: int = 10) -> None:
    results = overlaps(load_chunks())
    print(f"{'shared':>7}  book (runs of {SHINGLE_WORDS} words also in an official guide)")
    for o in results[:top]:
        flag = "  <- twin? add to LIBRARY_SKIP in config.py" if o.share >= TWIN_SHARE else ""
        print(f"{o.share:7.1%}  {o.file}{flag}")
    twins = sum(1 for o in results if o.share >= TWIN_SHARE)
    print(f"\n{twins} of {len(results)} books at {TWIN_SHARE:.0%} or more.")
