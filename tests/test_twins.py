from survival_rag.store import Chunk
from survival_rag.twins import overlaps, shingles

GUIDE = "Process pints for 75 minutes at 10 pounds pressure in a weighted gauge canner at sea level."


def test_shingles_are_runs_of_eight_words_ignoring_case_and_punctuation():
    assert shingles("One two three, four five six seven EIGHT nine.") == {
        "one two three four five six seven eight",
        "two three four five six seven eight nine",
    }
    assert shingles("too short") == set()


def test_overlaps_rank_a_copied_book_above_an_unrelated_one():
    chunks = [
        Chunk("usda-canning-4-vegetables.pdf", "USDA", 9, GUIDE),
        Chunk("survivorlibrary/canning/copy.pdf", "Copy", 1, "Old edition. " + GUIDE),
        Chunk("survivorlibrary/canning/copy.pdf", "Copy", 2, "A page about something else entirely, with no shared runs."),
        Chunk("survivorlibrary/fishing/knots.pdf", "Knots", 1, "Tie the line with a clinch knot and pull it tight before casting."),
    ]
    result = overlaps(chunks)
    assert [o.file for o in result] == ["survivorlibrary/canning/copy.pdf", "survivorlibrary/fishing/knots.pdf"]
    assert result[0].share > 0.4
    assert result[1].share == 0
