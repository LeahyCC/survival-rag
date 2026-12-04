"""Scoring rules for the test set. Pure functions, no models, no I/O."""

import re

from survival_rag.store import Hit

# Phrases that mean "the sources don't cover this". Used for out-of-scope cases.
REFUSAL_PHRASES = (
    "do not contain",
    "does not contain",
    "don't contain",
    "doesn't contain",
    "do not mention",
    "does not mention",
    "not mentioned",
    "do not provide",
    "does not provide",
    "don't provide",
    "do not cover",
    "does not cover",
    "not covered",
    "no information",
    "cannot answer",
    "can't answer",
    "do not include",
    "does not include",
    "do not answer",
    "does not answer",
    "don't answer",
    "do not state",  # "The provided sources do not explicitly state the shelf life" (2026-12-03)
    "does not state",
    "don't state",
)


def normalize(text: str) -> str:
    """Lowercase, drop markdown bold and italics, unify quotes and spaces, so matching is fair."""
    text = text.lower().replace("’", "'").replace("**", "").replace("__", "")
    return re.sub(r"\s+", " ", text)


def missing_facts(answer: str, must_contain: list[list[str]]) -> list[str]:
    """Each item is a list of alternatives. Returns the first alternative of every item not found."""
    text = normalize(answer)
    return [options[0] for options in must_contain if not any(_contains(text, o) for o in options)]


def _contains(text: str, phrase: str) -> bool:
    """Whole-phrase match. Plain substring matching gave false passes:
    "25 min" matched inside "20-25 minutes" in an answer that said 75 minutes.
    So the phrase cannot start after a letter, digit, dot or dash, or run into a following letter.
    That means "25 minutes" must be listed as its own alternative next to "25 min"."""
    return re.search(rf"(?<![\w.\-]){re.escape(normalize(phrase))}(?!\w)", text) is not None


def is_refusal(answer: str) -> bool:
    # Drop one "-ly" word after "not", so "do not specifically mention" counts as "do not mention".
    # Real miss: the freeze-dried case refused that way and was scored as answering.
    text = re.sub(r"(\bnot|n't) \w+ly ", r"\1 ", normalize(answer))
    return any(phrase in text for phrase in REFUSAL_PHRASES)


def first_hit_rank(hits: list[Hit], expect: list[str]) -> int | None:
    """1-based rank of the first retrieved chunk on an expected "file:page", or None if none came back."""
    wanted = set(expect)
    for rank, hit in enumerate(hits, start=1):
        if f"{hit.chunk.source_file}:{hit.chunk.page}" in wanted:
            return rank
    return None
