"""Answer a question: retrieve chunks, hand them to the chat model, stream the reply."""

from collections.abc import Iterator

import ollama

from survival_rag import config, embeddings
from survival_rag.rerank import rerank
from survival_rag.store import Hit, Index

SYSTEM_PROMPT = """You answer survival, preparedness, food and water questions using ONLY the numbered sources given.

Rules:
- Cite the source number in square brackets after each fact, like [2].
- If the sources do not answer the question, say so plainly. Do not fill gaps from memory.
- Give quantities, times and temperatures exactly as the source states them.
- Keep it short and practical: steps first, background after.
- For medical, food-safety or water-safety steps, copy the source's warnings too.
- Each source shows its publication year. Many are from the 1800s and early 1900s.
  When sources disagree, follow the newest one and say the older advice is outdated.
- Never give food-safety or medical advice from before 1950 as current practice.
  If only an old source covers it, say how old it is and that modern guidance may differ."""


def retrieve(index: Index, question: str, k: int = config.TOP_K) -> list[Hit]:
    query_vector = embeddings.embed_query(question)
    if not config.RERANK:
        return index.search_pages(question, query_vector, k)
    # Search wide and rerank chunks, then hand the model the best k *pages* (see PAGE_MAX_CHARS).
    # The reranker sees chunks, not pages: the 9B judge scored the FEMA generator chunk 10 but its
    # whole 3,100-character page 5, because the rest of the page is about other hazards.
    candidates = index.search(question, query_vector, config.RERANK_CANDIDATES)
    return index.as_pages(rerank(question, candidates, len(candidates)), k)


def build_prompt(question: str, hits: list[Hit]) -> str:
    """The 'augmented' part of RAG: paste the retrieved text in front of the question."""
    blocks = [f"[{n}] {source_label(hit)}\n{hit.chunk.text}" for n, hit in enumerate(hits, start=1)]
    return "Sources:\n\n" + "\n\n---\n\n".join(blocks) + f"\n\nQuestion: {question}"


def source_label(hit: Hit) -> str:
    """'Title (1917), page 12'. The year is there so old advice is visible to the model and the reader."""
    year = f" ({hit.chunk.year})" if hit.chunk.year else " (year unknown)"
    return f"{hit.chunk.title}{year}, page {hit.chunk.page}"


def answer(question: str, hits: list[Hit]) -> Iterator[str]:
    stream = ollama.chat(
        model=config.CHAT_MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_prompt(question, hits)},
        ],
        stream=True,
        think=False,  # skip the model's hidden reasoning pass: faster, and the sources do the work
        # temperature 0: the same sources give the same answer. The model's default (1) made two
        # identical eval runs score 34/40 and 32/40, which hides whether a change helped.
        # num_ctx: TOP_K pages of up to PAGE_MAX_CHARS (about 1,500 tokens each) plus the answer.
        options={"num_ctx": 16384, "temperature": 0},
    )
    for part in stream:
        yield part.message.content or ""
