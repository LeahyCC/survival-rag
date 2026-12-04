"""Rerank: search wide, then read each candidate closely and keep the best few.

Why: the embedding model squeezes each chunk into one vector ahead of time, without
knowing the question. That is fast but blurry, so the right page can land 36th.
A reranker reads the question and one passage *together*, which is much more
accurate and much slower. So: vector search picks RERANK_CANDIDATES chunks in
milliseconds, the reranker reorders them, and only the top pages go to the answer model.

Two scorers, picked by RERANK_MODEL:
- a Hugging Face id ("Qwen/Qwen3-Reranker-4B"): a model trained for exactly this job,
  run with PyTorch on its own GPU. It gives a score from 0 to 1, so there are no ties.
- an Ollama chat model ("qwen3.5:9b"): asked to "rate this passage 0 to 10". Ollama has
  no reranker endpoint, so this was the first version. Whole-number scores tie a lot.
"""

import re
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import cache
from typing import TYPE_CHECKING

import ollama

from survival_rag import config
from survival_rag.store import Hit

if TYPE_CHECKING:
    from transformers import PreTrainedModel, PreTrainedTokenizerBase


def rerank(question: str, hits: list[Hit], k: int) -> list[Hit]:
    texts = [hit.chunk.text for hit in hits]
    scorer = score_with_reranker if "/" in config.RERANK_MODEL else score_with_judge
    return order_by_scores(hits, scorer(question, texts), k)


def order_by_scores(hits: list[Hit], scores: list[float], k: int) -> list[Hit]:
    """Highest reranker score first. Ties keep the search order (sorted() is stable)."""
    ranked = sorted(zip(hits, scores), key=lambda pair: pair[1], reverse=True)
    return [hit for hit, _ in ranked[:k]]


# --- Qwen3-Reranker (Hugging Face, PyTorch) ---
#
# Qwen3-Reranker is a chat model trained to answer one question: "does this document meet the
# query, yes or no?". The score is the probability it gives "yes" as its next word. The prompt
# layout below is the one from the model card and must not change, or the scores drift.
# https://huggingface.co/Qwen/Qwen3-Reranker-4B

RERANK_INSTRUCTION = (
    "Given a survival or preparedness question, retrieve passages from field manuals and guides that answer it"
)
_PREFIX = (
    "<|im_start|>system\nJudge whether the Document meets the requirements based on the Query and the "
    'Instruct provided. Note that the answer can only be "yes" or "no".<|im_end|>\n<|im_start|>user\n'
)
_SUFFIX = "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"

# 32 pairs per GPU pass: a chunk is about 300 tokens with the prompt, so a batch needs well under 1 GB.
RERANK_BATCH = 32
# A chunk is at most ~400 tokens. The cap only guards against a page-sized input by mistake.
RERANK_MAX_TOKENS = 2048

# One GPU, one batch at a time. The web server answers questions on several threads.
_gpu_lock = threading.Lock()


def format_pair(question: str, passage: str) -> str:
    """One (question, passage) pair in the model card's layout."""
    return f"{_PREFIX}<Instruct>: {RERANK_INSTRUCTION}\n<Query>: {question}\n<Document>: {passage}{_SUFFIX}"


@cache
def _load_reranker() -> tuple["PreTrainedTokenizerBase", "PreTrainedModel"]:
    """Load once, on the first question (about 8 GB from disk, a few seconds). Imported here so the
    rest of the app, the tests and `rag ingest` don't pay PyTorch's start-up time."""
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    # padding_side="left": every row then ends at the same position, where the yes/no word is read.
    tokenizer = AutoTokenizer.from_pretrained(config.RERANK_MODEL, padding_side="left")
    device = config.RERANK_DEVICE if torch.cuda.is_available() else "cpu"
    model = AutoModelForCausalLM.from_pretrained(config.RERANK_MODEL, dtype=torch.bfloat16).to(device).eval()
    return tokenizer, model


def score_with_reranker(question: str, passages: list[str]) -> list[float]:
    import torch

    tokenizer, model = _load_reranker()
    yes_id = tokenizer.convert_tokens_to_ids("yes")
    no_id = tokenizer.convert_tokens_to_ids("no")
    # Every row in a batch is padded to the longest one, so batch similar lengths together.
    by_length = sorted(range(len(passages)), key=lambda i: len(passages[i]))
    scores = [0.0] * len(passages)
    with _gpu_lock, torch.inference_mode():
        for start in range(0, len(by_length), RERANK_BATCH):
            ids = by_length[start : start + RERANK_BATCH]
            batch = [format_pair(question, passages[i]) for i in ids]
            inputs = tokenizer(
                batch, padding=True, truncation=True, max_length=RERANK_MAX_TOKENS, return_tensors="pt"
            ).to(model.device)
            # logits_to_keep=1: only the last position matters. Scoring all ~400 positions against the
            # 150k-word vocabulary took 13.7 GB of GPU memory for a batch of 32.
            last = model(**inputs, logits_to_keep=1).logits[:, -1, :]
            # P(yes) out of yes + no only, the way the model card scores it.
            pair = torch.stack([last[:, no_id], last[:, yes_id]], dim=1).float()
            for i, score in zip(ids, torch.softmax(pair, dim=1)[:, 1].tolist()):
                scores[i] = score
    return scores


# --- LLM judge (Ollama chat model) ---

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
