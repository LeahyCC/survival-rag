import pytest

from survival_rag.chunking import clean_text, split_text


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


def test_clean_text_turns_control_characters_into_spaces():
    assert clean_text("process\x18time\x18for\x18Snap") == "process time for Snap"


def test_clean_text_rejoins_hyphenated_words():
    assert clean_text("purifi-\ncation") == "purification"
