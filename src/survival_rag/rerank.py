"""Rerank: search wide, then read each candidate closely and keep the best few.

Why: the embedding model squeezes each chunk into one vector ahead of time, without
knowing the question. That is fast but blurry, so the right page can land 36th.
A reranker reads the question and one passage *together*, which is much more
accurate and much slower. So: vector search picks RERANK_CANDIDATES chunks in
milliseconds, the reranker reorders them, and only the top pages go to the answer model.

The reranker is an Ollama chat model (RERANK_MODEL) asked to "rate this passage 0 to 10".
Ollama has no reranker endpoint. A model trained only for reranking (Qwen3-Reranker-4B,
run with PyTorch) was tried on 2026-12-03: 3 times faster but it scored 50/51 to this
judge's 51/51, so it was removed. See the README score history.
"""

import re
from concurrent.futures import ThreadPoolExecutor

import ollama

from survival_rag import config
from survival_rag.sources import is_official_guide
from survival_rag.store import Hit

PROMPT = """Question: {question}

Passage:
{passage}

Does this passage contain the answer to the question? Rate it from 0 to 10:
0 = unrelated, 5 = same topic but not the answer, 10 = states the answer directly.
Reply with the number only."""

# Ollama can work on several requests at once; the GPU is mostly idle between short calls.
PARALLEL_CALLS = 8


def rerank(question: str, hits: list[Hit], k: int) -> list[Hit]:
    scores = score_with_judge(question, [hit.chunk.text for hit in hits])
    # The judge scores whole numbers, so six or more passages often tie at 10. An official guide
    # (USDA, EPA, FEMA, the Army manual) then goes ahead of a library book. Measured 2026-12-03:
    # answers stayed 51/51, MRR rose from 0.737 to 0.862, and flood's page moved from 6th to 2nd.
    # It only breaks ties, so a book the judge scored higher still wins.
    official = [is_official_guide(hit.chunk.source_file) for hit in hits]
    return order_by_scores(hits, scores, k, wins_ties=official)


def order_by_scores(hits: list[Hit], scores: list[float], k: int, wins_ties: list[bool] | None = None) -> list[Hit]:
    """Highest score first. On a tie, hits marked in wins_ties go first; otherwise the search order
    stays (sorted() is stable, also in reverse)."""
    ties = wins_ties or [False] * len(hits)
    ranked = sorted(zip(hits, scores, ties), key=lambda t: (t[1], t[2]), reverse=True)
    return [hit for hit, _, _ in ranked[:k]]


def parse_score(reply: str) -> int:
    """First number 0-10 in the reply. Anything unreadable counts as 0 (not relevant)."""
    match = re.search(r"\d+", reply)
    if match is None:
        return 0
    return min(int(match.group()), 10)


def score_passage(question: str, passage: str) -> int:
    reply = ollama.chat(
        model=config.RERANK_MODEL,
        messages=[{"role": "user", "content": PROMPT.format(question=question, passage=passage)}],
        think=False,
        options={"temperature": 0, "num_predict": 4},  # a number is all we need
    )
    return parse_score(reply.message.content or "")


def score_with_judge(question: str, passages: list[str]) -> list[float]:
    with ThreadPoolExecutor(max_workers=PARALLEL_CALLS) as pool:
        return [float(s) for s in pool.map(lambda p: score_passage(question, p), passages)]
