import pytest

from survival_rag.chunking import join_chunks, split_text


def test_short_text_is_one_chunk():
    assert split_text("Boil water for one minute.", 1000, 100) == ["Boil water for one minute."]


def test_no_chunk_exceeds_max():
    text = "\n\n".join(f"Paragraph {i}. " + "word " * 60 for i in range(30))
    chunks = split_text(text, 500, 80)
    assert len(chunks) > 1
    assert all(len(c) <= 500 for c in chunks)


def test_overlap_repeats_the_tail_of_the_previous_chunk():
    text = "\n\n".join(f"Sentence number {i} about shelter." for i in range(60))
    chunks = split_text(text, 300, 60)
    for prev, nxt in zip(chunks, chunks[1:]):
        first_line = nxt.split("\n\n")[0]
        assert first_line in prev


def test_long_paragraph_splits_on_sentence_end():
    text = "Find water first. " * 100
    chunks = split_text(text, 200, 0)
    assert all(c.endswith(".") for c in chunks)


def test_overlap_must_be_smaller_than_max():
    with pytest.raises(ValueError):
        split_text("x", 100, 100)


def test_join_chunks_undoes_split_text():
    # Paragraphs of different lengths, so some chunks start with an overlap and some don't fit one.
    paragraphs = [(f"Step {i}. " + "Keep the jar upright and hot. " * (i % 7 + 1)).strip() for i in range(40)]
    text = "\n\n".join(paragraphs)
    chunks = split_text(text, 500, 120)
    assert len(chunks) > 5
    assert join_chunks(chunks, 120) == text


def test_join_chunks_keeps_a_real_paragraph_that_matches_by_chance():
    # The second chunk opens with a paragraph longer than any overlap, so it is real text, not a repeat.
    line = "Six inches of moving water may be enough to knock you off your feet. " * 3
    joined = join_chunks([f"Intro.\n\n{line}", f"{line}\n\nMore."], 50)
    assert joined == f"Intro.\n\n{line}\n\n{line}\n\nMore."

