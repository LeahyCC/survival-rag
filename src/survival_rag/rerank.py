"""Rerank: search wide, then read each candidate closely and keep the best few.

Why: the embedding model squeezes each chunk into one vector ahead of time, without
knowing the question. That is fast but blurry, so the right page can land 10th.
A reranker looks at the question and one passage *together*, which is much more
accurate and much slower. So: vector search picks 30 candidates in milliseconds,
the reranker reorders those 30, and only the top 6 go to the answering model.

Ollama has no dedicated reranker endpoint, so this uses a chat model as the judge
("rate this passage 0 to 10"). A dedicated cross-encoder (bge-reranker, Qwen3-Reranker)
is the other common choice; it needs PyTorch and a model download.
"""

import re
from concurrent.futures import ThreadPoolExecutor

import ollama

from survival_rag import config
from survival_rag.store import Hit

PROMPT = """Question: {question}

Passage:
{passage}

Does this passage contain the answer to the question? Rate it from 0 to 10:
0 = unrelated, 5 = same topic but not the answer, 10 = states the answer directly.
Reply with the number only."""

# Ollama can work on several requests at once; the GPU is mostly idle between short calls.
PARALLEL_CALLS = 8


def parse_score(reply: str) -> int:
    """First number 0-10 in the reply. Anything unreadable counts as 0 (not relevant)."""
    match = re.search(r"\d+", reply)
    if match is None:
        return 0
    return min(int(match.group()), 10)


def order_by_scores(hits: list[Hit], scores: list[int], k: int) -> list[Hit]:
    """Highest reranker score first. Ties keep the search order (sorted() is stable)."""
    ranked = sorted(zip(hits, scores), key=lambda pair: pair[1], reverse=True)
    return [hit for hit, _ in ranked[:k]]


def score_passage(question: str, passage: str) -> int:
    reply = ollama.chat(
        model=config.RERANK_MODEL,
        messages=[{"role": "user", "content": PROMPT.format(question=question, passage=passage)}],
        think=False,
        options={"temperature": 0, "num_predict": 4},  # a number is all we need
    )
    return parse_score(reply.message.content or "")


def rerank(question: str, hits: list[Hit], k: int) -> list[Hit]:
    with ThreadPoolExecutor(max_workers=PARALLEL_CALLS) as pool:
        scores = list(pool.map(lambda hit: score_passage(question, hit.chunk.text), hits))
    return order_by_scores(hits, scores, k)
