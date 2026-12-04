from survival_rag.rerank import order_by_scores, parse_score, rerank
from survival_rag.store import Chunk, Hit


def hit(page: int) -> Hit:
    return Hit(Chunk("a.pdf", "A", page, "text"), 0.5)


def test_parse_score_reads_the_first_number():
    assert parse_score("8") == 8
    assert parse_score("Score: 7/10") == 7


def test_parse_score_caps_and_defaults():
    assert parse_score("42") == 10
    assert parse_score("I cannot tell.") == 0


def test_order_by_scores_puts_best_first_and_keeps_k():
    hits = [hit(1), hit(2), hit(3)]
    assert [h.chunk.page for h in order_by_scores(hits, [2, 9, 5], 2)] == [2, 3]


def test_ties_keep_the_search_order():
    hits = [hit(1), hit(2), hit(3)]
    assert [h.chunk.page for h in order_by_scores(hits, [7, 7, 7], 3)] == [1, 2, 3]


def test_marked_hits_win_ties_but_not_higher_scores():
    hits = [hit(1), hit(2), hit(3)]
    ranked = order_by_scores(hits, [10, 10, 9], 3, wins_ties=[False, True, True])
    assert [h.chunk.page for h in ranked] == [2, 1, 3]


def test_rerank_puts_an_official_guide_ahead_of_a_tied_library_book(monkeypatch):
    book = Hit(Chunk("survivorlibrary/canning/old-1917.pdf", "Old", 54, "text"), 0.6)
    usda = Hit(Chunk("usda-canning-4-vegetables.pdf", "USDA", 9, "text"), 0.5)
    monkeypatch.setattr("survival_rag.rerank.score_with_judge", lambda question, texts: [10.0, 10.0])
    assert rerank("q", [book, usda], 2) == [usda, book]
