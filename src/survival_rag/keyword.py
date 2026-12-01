"""Keyword search (BM25) and the fusion that merges it with vector search.

Why both: vector search matches meaning ("make water safe" finds "disinfection"),
but it can miss an exact word that matters, like "poisonous" or "FM 21-76".
Keyword search is the opposite: exact words, no sense of meaning.
Hybrid search runs both and merges the two rankings.

BM25 in one sentence: a chunk scores higher when it contains the query's words,
more so for rare words (IDF), with diminishing returns for repeats (k1),
and a penalty for long chunks that match by sheer size (b).
"""

import math
import re
from collections import Counter, defaultdict

import numpy as np

# Standard BM25 settings. k1: how fast repeats stop helping. b: how much length is penalized.
K1 = 1.5
B = 0.75

# Words too common to say anything about which chunk is right.
STOPWORDS = frozenset(
    "a an and are as at be by can could did do does for from how i if in is it me my of on or "
    "should so that the this to use was what when where which who why will with would you your".split()
)


def tokenize(text: str) -> list[str]:
    """Lowercase words, stopwords removed, a trailing plural "s" cut so "jars" matches "jar"."""
    tokens = []
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        if word in STOPWORDS:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        tokens.append(word)
    return tokens


class BM25:
    def __init__(self, documents: list[str]) -> None:
        self.size = len(documents)
        doc_tokens = [tokenize(d) for d in documents]
        self.lengths = np.array([len(t) for t in doc_tokens], dtype=np.float32)
        self.avg_length = float(self.lengths.mean()) if self.size else 0.0
        # Inverted index: word -> which chunks contain it, and how often.
        postings: dict[str, tuple[list[int], list[int]]] = defaultdict(lambda: ([], []))
        for doc_id, tokens in enumerate(doc_tokens):
            for word, count in Counter(tokens).items():
                postings[word][0].append(doc_id)
                postings[word][1].append(count)
        self.postings = {w: (np.array(ids), np.array(tfs, dtype=np.float32)) for w, (ids, tfs) in postings.items()}

    def scores(self, query: str) -> np.ndarray:
        """One score per chunk. 0 means no query word appears in it."""
        scores = np.zeros(self.size, dtype=np.float32)
        for word in set(tokenize(query)):
            if word not in self.postings:
                continue
            ids, tf = self.postings[word]
            idf = math.log(1 + (self.size - len(ids) + 0.5) / (len(ids) + 0.5))
            length_norm = 1 - B + B * self.lengths[ids] / self.avg_length
            scores[ids] += idf * tf * (K1 + 1) / (tf + K1 * length_norm)
        return scores


def reciprocal_rank_fusion(rankings: list[list[int]], k: int = 60) -> list[int]:
    """Merge ranked lists of chunk ids into one.

    Each list gives a chunk 1 / (k + rank) points. Only ranks are used, never raw scores,
    because cosine similarity (0 to 1) and BM25 (0 to 20 or so) are on different scales.
    k = 60 comes from the original paper (Cormack et al., 2009) and is the usual default:
    it stops the very top rank of one list from outweighing agreement between lists.
    """
    points: dict[int, float] = defaultdict(float)
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking, start=1):
            points[doc_id] += 1 / (k + rank)
    return sorted(points, key=lambda doc_id: points[doc_id], reverse=True)
