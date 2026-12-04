from survival_rag.rerank import format_pair, order_by_scores, parse_score
from survival_rag.store import Chunk, Hit


def test_format_pair_follows_the_model_card_layout():
    text = format_pair("How long to boil water?", "Boil for 1 minute.")
    assert text.startswith("<|im_start|>system\nJudge whether the Document")
    assert "\n<Query>: How long to boil water?\n<Document>: Boil for 1 minute.<|im_end|>" in text
    # The model reads its yes/no answer right after an empty thinking block.
    assert text.endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n")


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
