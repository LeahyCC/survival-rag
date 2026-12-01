from survival_rag.cleaning import clean_text, find_running_headers, remove_noise_lines

HEADER = "FM 21-76 US ARMY SURVIVAL MANUAL Reprinted as permitted"


def body(n: int) -> str:
    """Eight lines that differ on every page, so the body sits away from the edges like a real page."""
    return "\n".join(f"Topic {chr(97 + n)} paragraph {chr(97 + i)}." for i in range(8))


def army_page(n: int) -> str:
    return f"{HEADER}\nPage {n} of 233\n{body(n)}\nEnd of section {chr(97 + n)}."


def test_clean_text_turns_control_characters_into_spaces():
    assert clean_text("process\x18time\x18for\x18Snap") == "process time for Snap"


def test_clean_text_rejoins_hyphenated_words():
    assert clean_text("purifi-\ncation") == "purification"


def test_running_header_and_page_numbers_are_removed():
    pages = [army_page(n) for n in range(1, 11)]
    headers = find_running_headers(pages)
    assert headers == {"FM #-# US ARMY SURVIVAL MANUAL Reprinted as permitted", "Page # of #"}
    assert remove_noise_lines(pages[0], headers) == f"{body(1)}\nEnd of section b."


def test_repeated_table_cells_are_kept():
    # "25 min" and "11 lb" end every canning table page. They are facts, not noise.
    pages = [f"{body(n)}\n25 min\n11 lb" for n in range(10)]
    assert find_running_headers(pages) == set()


def test_rare_lines_are_not_headers():
    pages = [f"Shelter\n{body(0)}"] + [f"Other {chr(97 + n)}\n{body(n + 1)}" for n in range(9)]
    assert "Shelter" not in find_running_headers(pages)


def test_contents_lines_are_removed():
    page = "CONTENTS\nWater purification ........................ 61\nFire craft . . . . . . . . 63\nReal text."
    assert remove_noise_lines(page, set()) == "CONTENTS\nReal text."
