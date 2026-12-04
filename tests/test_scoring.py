from survival_rag.evals import load_cases
from survival_rag.scoring import first_hit_rank, is_refusal, missing_facts
from survival_rag.library import list_books
from survival_rag.sources import load_sources
from survival_rag.store import Chunk, Hit


def hit(file: str, page: int) -> Hit:
    return Hit(Chunk(file, "t", page, "text"), 0.5)


def test_missing_facts_accepts_any_alternative_and_ignores_bold():
    answer = "Process for **25 minutes** at 11 lb."
    assert missing_facts(answer, [["25 min", "25 minutes"], ["11 lb"]]) == []


def test_missing_facts_needs_whole_phrases():
    # Real false pass: this answer said 75 minutes, but "25 min" matched inside "20-25 minutes".
    assert missing_facts("75 minutes, typically 20-25 minutes for pints", [["25 min", "25 minutes"]]) == ["25 min"]
    assert missing_facts("Wait 125 minutes.", [["25 minutes"]]) == ["25 minutes"]
    assert missing_facts("Heat to 240°F.", [["240"]]) == []
    assert missing_facts("Use 5% vinegar.", [["5%"]]) == []


def test_missing_facts_reports_what_is_absent():
    assert missing_facts("Boil it.", [["one minute", "1 minute"]]) == ["one minute"]


def test_is_refusal_handles_curly_apostrophes():
    assert is_refusal("The sources don’t contain anything about rifles.")
    assert is_refusal("The sources provided do not answer the question.")
    assert not is_refusal("Use a .308 rifle.")


def test_is_refusal_allows_an_adverb_after_not():
    assert is_refusal('The provided sources do not specifically mention "freeze-dried" food.')
    assert is_refusal("They don't directly answer that.")
    assert not is_refusal("Boil it for one minute. This is not merely a suggestion.")
    assert is_refusal("The provided sources do not explicitly state the shelf life for freeze-dried food.")


def test_first_hit_rank():
    hits = [hit("a.pdf", 3), hit("b.pdf", 9), hit("a.pdf", 1)]
    assert first_hit_rank(hits, ["a.pdf:1", "b.pdf:9"]) == 2
    assert first_hit_rank(hits, ["c.pdf:1"]) is None


def test_every_case_points_at_a_real_source():
    files = {s.file for s in load_sources()}
    # Library books are checked only where the mirror is downloaded (it lives outside the repo).
    books = {f"survivorlibrary/{b.category}/{b.path.name}" for b in list_books()}
    for case in load_cases():
        for target in case.expect:
            file, page = target.rsplit(":", 1)
            if file.startswith("survivorlibrary/"):
                assert not books or file in books, f"{case.id}: unknown library book {file}"
            else:
                assert file in files, f"{case.id}: unknown file {file}"
            assert int(page) >= 1
        assert case.refuse or case.must_contain, f"{case.id}: nothing to check in the answer"


def test_source_label_shows_the_year_or_says_unknown():
    from survival_rag.ask import source_label

    assert source_label(Hit(Chunk("a.pdf", "Canning Guide", 12, "t", 1917), 0.5)) == "Canning Guide (1917), page 12"
    assert source_label(Hit(Chunk("a.pdf", "Canning Guide", 12, "t"), 0.5)) == "Canning Guide (year unknown), page 12"
