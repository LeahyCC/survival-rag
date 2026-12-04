"""Split text into overlapping chunks. Pure functions, no I/O."""

import re


def split_text(text: str, max_chars: int, overlap: int) -> list[str]:
    """Pack paragraphs into chunks of at most `max_chars`.

    Why paragraphs first: cutting on a paragraph break keeps one idea per chunk.
    Only a paragraph longer than `max_chars` gets cut mid-way, and then on a
    sentence or word boundary when one is near.
    """
    if overlap >= max_chars:
        raise ValueError("overlap must be smaller than max_chars")

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    pieces: list[str] = []
    for paragraph in paragraphs:
        pieces.extend(_hard_split(paragraph, max_chars))

    chunks: list[str] = []
    current = ""
    for piece in pieces:
        candidate = f"{current}\n\n{piece}" if current else piece
        if len(candidate) <= max_chars:
            current = candidate
            continue
        chunks.append(current)
        # Start the next chunk with the tail of this one (the overlap).
        tail = _overlap_tail(current, overlap)
        current = f"{tail}\n\n{piece}" if tail and len(tail) + len(piece) + 2 <= max_chars else piece
    if current:
        chunks.append(current)
    return chunks


def join_chunks(chunks: list[str], overlap: int) -> str:
    """Undo split_text: glue consecutive chunks back together, dropping each repeated overlap.

    split_text starts a chunk with the tail of the one before (shorter than `overlap`), then a
    paragraph break. So when a chunk's opening, up to a paragraph break within `overlap` characters,
    is exactly how the previous chunk ends, that opening is the overlap. The longest such opening
    wins, since a tail can span a paragraph break.
    """
    if not chunks:
        return ""
    text = chunks[0]
    for chunk in chunks[1:]:
        overlap_end = 0
        for match in re.finditer(r"\n\n", chunk[: overlap + 2]):
            if text.endswith(chunk[: match.start()]):
                overlap_end = match.end()
        text = f"{text}\n\n{chunk[overlap_end:]}"
    return text


def _overlap_tail(chunk: str, overlap: int) -> str:
    """Last `overlap` characters of a chunk, starting on a whole word."""
    if overlap == 0 or len(chunk) <= overlap:
        return ""
    tail = chunk[-overlap:]
    space = tail.find(" ")
    return tail[space + 1 :] if space != -1 else tail


def _hard_split(paragraph: str, max_chars: int) -> list[str]:
    """Cut one over-long paragraph, preferring a sentence end, then a space."""
    out: list[str] = []
    rest = paragraph
    while len(rest) > max_chars:
        window = rest[:max_chars]
        cut = max(window.rfind(". "), window.rfind("? "), window.rfind("! "))
        if cut < max_chars // 2:  # no sentence end in the back half: settle for a space
            cut = window.rfind(" ")
        if cut <= 0:  # one giant word: just cut it
            cut = max_chars - 1
        out.append(rest[: cut + 1].strip())
        rest = rest[cut + 1 :].strip()
    if rest:
        out.append(rest)
    return out
