from survival_rag.keyword import BM25, reciprocal_rank_fusion, tokenize

DOCS = [
    "To avoid potentially poisonous plants, stay away from milky sap.",
    "Edible plants are a valuable source of food in the wild.",
    "Bring water to a rolling boil for one minute.",
]


def test_tokenize_drops_stopwords_and_plurals():
    assert tokenize("How do I can the jars?") == ["jar"]
    assert tokenize("Glass") == ["glass"]  # "ss" is not a plural


def test_bm25_ranks_the_chunk_with_the_rare_word_first():
    scores = BM25(DOCS).scores("is this plant poisonous")
    assert scores.argmax() == 0


def test_bm25_gives_zero_when_no_word_matches():
    scores = BM25(DOCS).scores("rifle caliber")
    assert scores.max() == 0


def test_rare_words_count_more_than_common_ones():
    docs = ["plant plant", "plant milky", "plant other"]
    scores = BM25(docs).scores("milky plant")
    assert scores[1] > scores[0]


def test_fusion_rewards_agreement_between_lists():
    # Chunk 2 is second in both lists; chunks 1 and 3 are each first in only one.
    assert reciprocal_rank_fusion([[1, 2, 4], [3, 2, 5]])[0] == 2


def test_fusion_keeps_chunks_found_by_only_one_search():
    assert set(reciprocal_rank_fusion([[1], [9]])) == {1, 9}
