"""Strip PDF noise from page text before chunking. Pure functions, no I/O.

Noise matters because every chunk gets embedded. If all 233 Army manual pages start with
the same reprint header, every chunk's vector carries a bit of that header, and chunks
look more alike than they are. Contents pages are worse: they hold every topic's name
next to a page number, so they match many questions and push real answers out.
"""

import re
from collections import Counter

# Running headers and footers sit in the first or last few lines of a page.
EDGE_LINES = 3
# A line counts as a running header if it sits at the edge of at least this share of pages.
REPEAT_SHARE = 0.3
MIN_REPEATS = 3
# Only lines with a real word count. Table cells like "25 min" or "15 lb" also repeat
# at page edges in the canning guides, and those are the facts we are here for.
_HAS_WORD = re.compile(r"[A-Za-z]{4,}")
# Contents and index entries: "Water purification ........... 61"
_DOT_LEADER = re.compile(r"\.{5,}|(?:\. ){5,}")


def clean_text(text: str) -> str:
    """Undo common PDF extraction mess so chunks read like prose."""
    text = text.replace("­", "")  # soft hyphens
    # Some PDFs (the USDA canning tables) encode spaces as control characters like \x18.
    # Left alone, "process time" becomes "processtime" and neither search can match it.
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f�]", " ", text)
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)  # re-join words hyphenated across lines
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def line_key(line: str) -> str:
    """Compare lines with numbers blanked, so "Page 3 of 233" and "Page 4 of 233" match."""
    return re.sub(r"\d+", "#", re.sub(r"\s+", " ", line)).strip()


def find_running_headers(pages: list[str]) -> set[str]:
    """Line keys that repeat at the top or bottom of many pages in one document."""
    counts: Counter[str] = Counter()
    for page in pages:
        lines = [line for line in page.splitlines() if line.strip()]
        edges = {line_key(line) for line in lines[:EDGE_LINES] + lines[-EDGE_LINES:]}
        counts.update(key for key in edges if _HAS_WORD.search(key))
    threshold = max(MIN_REPEATS, REPEAT_SHARE * len(pages))
    return {key for key, count in counts.items() if count >= threshold}


def remove_noise_lines(page: str, running_headers: set[str]) -> str:
    """Drop running headers and contents-style lines from one page."""
    # Most books have no running headers. Skip the per-line key then: it was a fifth of ingest time.
    kept = [
        line
        for line in page.splitlines()
        if not (running_headers and line_key(line) in running_headers) and not _DOT_LEADER.search(line)
    ]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
