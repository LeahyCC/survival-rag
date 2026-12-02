"""Staging keeps crawled pages in SQLite. Every database here is under tmp_path; nothing touches the network."""

import os
import sqlite3
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from picker_fakes import html, make
from survival_rag import cli, config
from survival_rag.picker import staging as staging_module
from survival_rag.picker.fetch import FetchedPage
from survival_rag.picker.staging import (
    ALREADY_STAGED,
    MIGRATIONS,
    Staging,
    content_hash,
    jaccard,
    run_crawl_job,
    word_shingles,
)
from survival_rag.picker.tags import ApprovalRefused, Preset, TagError

FIXTURES = Path(__file__).parent / "fixtures"
BASE = "https://www.example.com"


@pytest.fixture(autouse=True)
def keep_out_of_the_real_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Point the configured staging folder at a tmp dir, and fail if any test creates it.

    Tests build their own Staging(tmp_path / ...). The configured folder is only reachable by code that
    forgot to take a path, so it must stay untouched.
    """
    configured = tmp_path / "configured-staging-dir"
    monkeypatch.setenv("RAG_PICKER_STAGING_DIR", str(configured))
    monkeypatch.setattr(config, "PICKER_STAGING_DIR", configured)
    yield
    assert not configured.exists(), "a test wrote into config.PICKER_STAGING_DIR"


@pytest.fixture
def staging(tmp_path: Path) -> Staging:
    return Staging(tmp_path / "db" / "picker.db")


def fetched(url: str, body: str) -> FetchedPage:
    return FetchedPage(
        url=url,
        final_url=url,
        status=200,
        content_type="text/html; charset=utf-8",
        headers={"content-type": "text/html; charset=utf-8", "etag": '"abc"'},
        html=body,
        size=len(body.encode()),
        fetched_at=datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
    )


def article(title: str, words: list[str]) -> str:
    return f"<html><head><title>{title}</title></head><body><main><h1>{title}</h1><p>{' '.join(words)}</p></main></body></html>"


def numbered(prefix: str, count: int) -> list[str]:
    return [f"{prefix}{n}" for n in range(count)]


def tag(staging: Staging, *page_ids: int, license: str = "public-domain") -> None:
    """Give pages the tags approval needs, for tests that are about something other than tags."""
    staging.set_page_tags(page_ids, ["water"], license, [])


# --- schema and migrations ------------------------------------------------------------------------


def test_new_database_gets_the_schema_and_version(staging: Staging) -> None:
    with sqlite3.connect(staging.path) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"jobs", "job_events", "pages", "sections"} <= tables
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()


def test_reopening_does_not_rerun_migrations_and_a_new_one_upgrades_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "picker.db"
    first = Staging(path)
    page_id = first.stage(fetched(f"{BASE}/a", article("Water", numbered("w", 60))))
    Staging(path)  # CREATE TABLE has no IF NOT EXISTS, so re-running migration 1 would raise here

    monkeypatch.setattr(staging_module, "MIGRATIONS", [*MIGRATIONS, "ALTER TABLE pages ADD COLUMN tag TEXT"])
    upgraded = Staging(path)
    Staging(path)  # and the added migration is not run twice either (a second ADD COLUMN would raise)

    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS) + 1
        assert conn.execute("SELECT tag FROM pages WHERE id = ?", (page_id,)).fetchone() == (None,)
    conn.close()
    detail = upgraded.get_page(page_id)
    assert detail is not None and detail.title == "Water"  # the old data survived


def test_staging_folder_comes_from_the_environment() -> None:
    result = subprocess.run(
        [sys.executable, "-I", "-c", "from survival_rag import config; print(config.PICKER_STAGING_DIR)"],
        env={**os.environ, "RAG_PICKER_STAGING_DIR": "somewhere-else"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "somewhere-else"


# --- the cache ----------------------------------------------------------------------------------------


def test_staging_as_the_cache_means_a_page_is_requested_once_across_fetchers(staging: Staging) -> None:
    routes = {"/": html()}
    first, first_site, _ = make(routes, cache=staging)
    first.crawl(f"{BASE}/", max_pages=1, max_depth=0)
    second, second_site, _ = make(routes, cache=staging)  # a new Fetcher with no memory of the first
    result = second.crawl(f"{BASE}/", max_pages=1, max_depth=0)

    assert first_site.paths() == ["/"]
    assert second_site.paths(include_robots=True) == []  # no page and not even robots.txt
    assert [p.url for p in result.pages] == [f"{BASE}/"]
    assert "text text" in result.pages[0].html


def test_get_rebuilds_the_fetched_page(staging: Staging) -> None:
    original = fetched(f"{BASE}/a", article("Water", numbered("w", 60)))
    staging.stage(original)
    restored = staging.get(original.url)
    assert restored is not None
    assert (restored.url, restored.final_url, restored.status, restored.content_type) == (
        original.url, original.final_url, 200, original.content_type,
    )  # fmt: skip
    assert restored.headers == original.headers
    assert restored.html == original.html
    assert restored.fetched_at == original.fetched_at
    assert staging.get(f"{BASE}/never-staged") is None


# --- staging a page -----------------------------------------------------------------------------------


def test_drought_page_is_stored_with_its_sections_in_order(staging: Staging) -> None:
    body = (FIXTURES / "ready_gov_drought.html").read_text(encoding="utf-8")
    page_id = staging.stage(fetched("https://www.ready.gov/drought", body))
    detail = staging.get_page(page_id)

    assert detail is not None
    assert detail.title == "Drought"
    assert detail.status == "staged"
    assert len(detail.content_hash) == 64
    assert detail.headers["etag"] == '"abc"'
    assert [s.heading for s in detail.sections] == [None, "Before a Drought", "During a Drought"]
    assert [s.position for s in detail.sections] == [0, 1, 2]
    assert all(len(s.content_hash) == 64 and s.status == "staged" for s in detail.sections)
    assert "## Before a Drought" in detail.sections[1].markdown


def test_content_hash_ignores_spacing_but_not_words() -> None:
    assert content_hash("Boil  water\nfor\t1 minute.") == content_hash("  Boil water for 1 minute. ")
    assert content_hash("Boil water") == content_hash("Boil water")  # non-breaking space
    assert content_hash("Boil water") != content_hash("Boil waters")


def test_exact_duplicate_points_at_the_earliest_page(staging: Staging) -> None:
    first = staging.stage(fetched(f"{BASE}/a", "<html><body><main><h1>Water</h1><p>Boil water for one minute. " + "Then cool it. " * 20 + "</p></main></body></html>"))
    second = staging.stage(fetched(f"{BASE}/copy", "<html><body>\n<main>\n  <h1>Water</h1>\n\n<p>Boil   water for one\nminute. " + "Then   cool it. " * 20 + "</p>\n</main></body></html>"))

    a, b = staging.get_page(first), staging.get_page(second)
    assert a is not None and b is not None
    assert a.content_hash == b.content_hash
    assert a.duplicate_of is None
    assert b.duplicate_of == first
    assert b.near_duplicate_of is None  # an exact copy is not also reported as a near one


def test_a_section_repeated_across_pages_is_flagged(staging: Staging) -> None:
    boiler = "<h2>Stay informed</h2><p>Sign up for alerts from your county emergency office today.</p>"
    one = staging.stage(fetched(f"{BASE}/1", f"<html><body><main><h1>Floods</h1><p>{'flood words ' * 30}</p>{boiler}</main></body></html>"))
    two = staging.stage(fetched(f"{BASE}/2", f"<html><body><main><h1>Fires</h1><p>{'fire words ' * 30}</p>{boiler}</main></body></html>"))

    first, second = staging.get_page(one), staging.get_page(two)
    assert first is not None and second is not None
    repeated_first = next(s for s in first.sections if s.heading == "Stay informed")
    repeated_second = next(s for s in second.sections if s.heading == "Stay informed")
    assert repeated_first.duplicate_of is None
    assert repeated_second.duplicate_of == repeated_first.id
    assert all(s.duplicate_of is None for s in second.sections if s.heading is None)  # the intros differ


def test_near_duplicate_is_flagged_and_an_unrelated_page_is_not(staging: Staging) -> None:
    words = numbered("w", 200)
    original = staging.stage(fetched(f"{BASE}/a", article("Guide", words)))
    revised = staging.stage(fetched(f"{BASE}/b", article("Guide", [*words, *numbered("extra", 10)])))  # about 95% shared
    unrelated = staging.stage(fetched(f"{BASE}/c", article("Guide", numbered("x", 200))))

    near = staging.get_page(revised)
    assert near is not None
    assert near.near_duplicate_of == original
    assert near.near_duplicate_score is not None and near.near_duplicate_score >= 0.9
    assert near.duplicate_of is None
    other = staging.get_page(unrelated)
    assert other is not None
    assert other.near_duplicate_of is None and other.near_duplicate_score is None
    first = staging.get_page(original)
    assert first is not None and first.near_duplicate_of is None


def test_shingle_helpers() -> None:
    assert word_shingles("one two three four five six") == {"one two three four five", "two three four five six"}
    assert word_shingles("only three words") == {"only three words"}
    assert word_shingles("") == set()
    assert jaccard({"a", "b"}, {"b", "c"}) == pytest.approx(1 / 3)
    assert jaccard(set(), {"a"}) == 0.0


def test_restaging_unchanged_content_keeps_the_approval(staging: Staging) -> None:
    page = fetched(f"{BASE}/a", article("Water", numbered("w", 60)))
    page_id = staging.stage(page)
    tag(staging, page_id)  # approving needs tags since feature 5
    staging.set_page_status([page_id], "approved")

    assert staging.stage(page) == page_id
    # A different fetch with identical text (new date, same words) is also unchanged.
    assert staging.stage(fetched(page.url, page.html.replace("<p>", "<p>\n"))) == page_id
    detail = staging.get_page(page_id)
    assert detail is not None
    assert detail.status == "approved"
    assert {s.status for s in detail.sections} == {"approved"}


def test_restaging_changed_content_resets_the_status_and_sections(staging: Staging) -> None:
    page_id = staging.stage(fetched(f"{BASE}/a", article("Water", numbered("w", 60))))
    tag(staging, page_id)  # approving needs tags since feature 5
    staging.set_page_status([page_id], "approved")
    before = staging.get_page(page_id)

    assert staging.stage(fetched(f"{BASE}/a", article("Water", numbered("changed", 60)))) == page_id
    after = staging.get_page(page_id)
    assert before is not None and after is not None
    assert after.content_hash != before.content_hash
    assert "changed0" in after.markdown
    assert after.status == "staged"
    assert {s.status for s in after.sections} == {"staged"}
    assert len(staging.list_pages()) == 1  # updated in place, not added


def test_changing_the_original_repoints_its_copies(staging: Staging) -> None:
    body = article("Water", numbered("w", 60))
    original = staging.stage(fetched(f"{BASE}/a", body))
    copy = staging.stage(fetched(f"{BASE}/b", body))
    assert staging.get_page(copy).duplicate_of == original  # type: ignore[union-attr]

    staging.stage(fetched(f"{BASE}/a", article("Water", numbered("other", 60))))
    detail = staging.get_page(copy)
    assert detail is not None and detail.duplicate_of is None  # no longer a copy of anything


def test_a_copy_whose_original_is_edited_becomes_a_near_copy(staging: Staging) -> None:
    words = numbered("w", 200)
    original = staging.stage(fetched(f"{BASE}/a", article("Guide", words)))
    copy = staging.stage(fetched(f"{BASE}/b", article("Guide", words)))
    before = staging.get_page(copy)
    assert before is not None and before.duplicate_of == original

    edited = [*words[:100], "changed", *words[101:]]  # one word in 200
    staging.stage(fetched(f"{BASE}/a", article("Guide", edited)))

    after = staging.get_page(copy)
    assert after is not None
    assert after.duplicate_of is None  # no longer an exact copy
    assert after.near_duplicate_of == original  # but still a near one
    assert after.near_duplicate_score is not None and after.near_duplicate_score >= 0.9


# --- approving ----------------------------------------------------------------------------------------


def test_set_page_status_changes_every_section(staging: Staging) -> None:
    body = (FIXTURES / "ready_gov_drought.html").read_text(encoding="utf-8")
    page_id = staging.stage(fetched("https://www.ready.gov/drought", body))
    other = staging.stage(fetched(f"{BASE}/a", article("Water", numbered("w", 60))))

    staging.set_page_status([page_id], "rejected")
    detail = staging.get_page(page_id)
    assert detail is not None
    assert detail.status == "rejected"
    assert {s.status for s in detail.sections} == {"rejected"}
    untouched = staging.get_page(other)
    assert untouched is not None and untouched.status == "staged"
    assert staging.counts() == {"staged": 1, "approved": 0, "rejected": 1}


def test_set_section_status_changes_only_the_chosen_sections(staging: Staging) -> None:
    body = (FIXTURES / "ready_gov_drought.html").read_text(encoding="utf-8")
    page_id = staging.stage(fetched("https://www.ready.gov/drought", body))
    detail = staging.get_page(page_id)
    assert detail is not None
    chosen = detail.sections[1].id

    staging.set_section_status([chosen], "approved")
    after = staging.get_page(page_id)
    assert after is not None
    assert [s.status for s in after.sections] == ["staged", "approved", "staged"]
    assert after.status == "staged"  # the page itself is not approved by approving one section


def test_an_invalid_status_is_refused_by_the_database(staging: Staging) -> None:
    page_id = staging.stage(fetched(f"{BASE}/a", article("Water", numbered("w", 60))))
    section_id = staging.get_page(page_id).sections[0].id  # type: ignore[union-attr]
    with pytest.raises(sqlite3.IntegrityError):
        staging.set_page_status([page_id], "bogus")  # type: ignore[arg-type]
    with pytest.raises(sqlite3.IntegrityError):
        staging.set_section_status([section_id], "bogus")  # type: ignore[arg-type]
    detail = staging.get_page(page_id)
    assert detail is not None and detail.status == "staged"  # the failed write was rolled back


def test_deleting_a_page_removes_its_sections(staging: Staging) -> None:
    page_id = staging.stage(fetched(f"{BASE}/a", article("Water", numbered("w", 60))))
    with sqlite3.connect(staging.path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("DELETE FROM pages WHERE id = ?", (page_id,))
        assert conn.execute("SELECT COUNT(*) FROM sections").fetchone() == (0,)
    conn.close()


# --- queries ------------------------------------------------------------------------------------------


def test_list_pages_filters(staging: Staging) -> None:
    body = article("Water", numbered("w", 60))
    one = staging.stage(fetched(f"{BASE}/a", body))
    two = staging.stage(fetched(f"{BASE}/b", body))  # exact copy of one
    three = staging.stage(fetched(f"{BASE}/fire", article("Fire", numbered("f", 60))))
    tag(staging, three)  # approving needs tags since feature 5
    staging.set_page_status([three], "approved")

    assert [p.id for p in staging.list_pages()] == [one, two, three]
    assert [p.id for p in staging.list_pages(status="approved")] == [three]
    assert [p.id for p in staging.list_pages(duplicates_only=True)] == [two]
    assert [p.id for p in staging.list_pages(search="fire")] == [three]  # in the URL and title
    assert [p.id for p in staging.list_pages(search="f12")] == [three]  # in the text
    assert [p.id for p in staging.list_pages(limit=1, offset=1)] == [two]


def test_search_treats_the_users_text_as_plain_text(staging: Staging) -> None:
    sure = staging.stage(fetched(f"{BASE}/sure", article("Sure", ["a", "100%", "sure", *numbered("w", 60)])))
    staging.stage(fetched(f"{BASE}/plain", article("Plain", numbered("p", 60))))

    assert staging.list_pages(search="%") == [p for p in staging.list_pages() if p.id == sure]  # only the real percent sign
    assert [p.id for p in staging.list_pages(search="100%")] == [sure]
    assert staging.list_pages(search="_") == []  # an underscore is not "any one character"
    assert staging.list_pages(search="' OR 1=1 --") == []
    assert staging.list_pages(search="'; DROP TABLE pages; --") == []
    assert len(staging.list_pages()) == 2  # and the table is still there


def test_page_and_job_lookups_of_missing_ids(staging: Staging) -> None:
    assert staging.get_page(999) is None
    assert staging.job(999) is None


def test_other_threads_can_read_and_write(staging: Staging) -> None:
    results: list[object] = []
    errors: list[BaseException] = []

    def work() -> None:
        try:
            page_id = staging.stage(fetched(f"{BASE}/thread", article("Thread", numbered("t", 60))))
            results.append((page_id, staging.counts()))
        except BaseException as error:  # noqa: BLE001 - the test reports whatever went wrong in the thread
            errors.append(error)

    worker = threading.Thread(target=work)
    worker.start()
    worker.join()
    assert errors == []
    assert results == [(1, {"staged": 1, "approved": 0, "rejected": 0})]
    assert staging.counts()["staged"] == 1  # and the main thread sees what the other one wrote


# --- tags ---------------------------------------------------------------------------------------------

DROUGHT = (FIXTURES / "ready_gov_drought.html").read_text(encoding="utf-8")


def make_v1_database(path: Path) -> None:
    """A database as the first release wrote it: migration 1 only, an approved page and a staged one."""
    with sqlite3.connect(path) as conn:
        conn.executescript(MIGRATIONS[0])
        conn.execute("PRAGMA user_version = 1")
        for page_id, url, status in ((1, f"{BASE}/old-approved", "approved"), (2, f"{BASE}/old-staged", "staged")):
            conn.execute(
                "INSERT INTO pages (id, url, final_url, title, fetched_at, http_status, content_type, headers, raw_html,"
                " markdown, content_hash, status) VALUES (?, ?, ?, 'Old', '2026-11-01T00:00:00+00:00', 200, 'text/html',"
                " '{}', '<p>x</p>', 'x', ?, ?)",
                (page_id, url, url, f"hash{page_id}", status),
            )
            conn.execute(
                "INSERT INTO sections (page_id, position, heading, level, markdown, content_hash, status)"
                " VALUES (?, 0, NULL, 1, 'x', ?, ?)",
                (page_id, f"s{page_id}", status),
            )
    conn.close()


def test_a_v1_database_upgrades_in_place_and_keeps_its_pages_and_statuses(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    make_v1_database(path)

    upgraded = Staging(path)

    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS) >= 2
    conn.close()
    approved, staged = upgraded.get_page(1), upgraded.get_page(2)
    assert approved is not None and staged is not None
    assert (approved.status, [s.status for s in approved.sections]) == ("approved", ["approved"])
    assert staged.status == "staged"
    # The new columns start empty and no preset is guessed for an old page.
    assert (approved.topics, approved.license, approved.safety_tags, approved.tags_from_preset) == ([], None, [], False)
    assert [p.id for p in upgraded.list_pages(untagged=True)] == [1, 2]


def test_the_tag_columns_only_hold_json_lists(staging: Staging) -> None:
    page_id = staging.stage(fetched(f"{BASE}/a", article("Water", numbered("w", 60))))
    with sqlite3.connect(staging.path) as conn:
        for bad in ("not json", '"a string"', '{"a": 1}'):
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute("UPDATE pages SET topics = ? WHERE id = ?", (bad, page_id))
    conn.close()


def test_tags_are_saved_in_vocabulary_order_and_a_bad_word_changes_nothing(staging: Staging) -> None:
    page_id = staging.stage(fetched(f"{BASE}/a", article("Water", numbered("w", 60))))
    staging.set_page_tags([page_id], ["fire", "water"], "cc-by", ["historical", "never-eat"])
    saved = staging.get_page(page_id)
    assert saved is not None
    assert (saved.topics, saved.license, saved.safety_tags) == (["water", "fire"], "cc-by", ["never-eat", "historical"])
    assert saved.tags_from_preset is False

    with pytest.raises(TagError):
        staging.set_page_tags([page_id], ["wter"], "cc-by", [])
    with pytest.raises(TagError):
        staging.set_page_tags([page_id], ["water"], "gpl", [])
    again = staging.get_page(page_id)
    assert again is not None and again.topics == ["water", "fire"] and again.license == "cc-by"


def test_approving_an_untagged_page_is_refused_and_nothing_changes(staging: Staging) -> None:
    page_id = staging.stage(fetched(f"{BASE}/a", article("Water", numbered("w", 60))))
    with pytest.raises(ApprovalRefused) as refused:
        staging.set_page_status([page_id], "approved")
    assert refused.value.untagged_page_ids == [page_id]
    assert f"#{page_id}" in str(refused.value)
    detail = staging.get_page(page_id)
    assert detail is not None
    assert detail.status == "staged" and {s.status for s in detail.sections} == {"staged"}


@pytest.mark.parametrize(("topics", "license"), [([], "cc-by"), (["water"], None)])
def test_a_topic_and_a_license_are_both_needed(staging: Staging, topics: list[str], license: str | None) -> None:
    page_id = staging.stage(fetched(f"{BASE}/a", article("Water", numbered("w", 60))))
    staging.set_page_tags([page_id], topics, license, [])
    with pytest.raises(ApprovalRefused):
        staging.set_page_status([page_id], "approved")


def test_a_bulk_approve_with_one_untagged_page_approves_none(staging: Staging) -> None:
    good = staging.stage(fetched(f"{BASE}/good", article("Good", numbered("g", 60))))
    other = staging.stage(fetched(f"{BASE}/other", article("Other", numbered("o", 60))))
    bad = staging.stage(fetched(f"{BASE}/bad", article("Bad", numbered("b", 60))))
    tag(staging, good, other)

    with pytest.raises(ApprovalRefused) as refused:
        staging.set_page_status([good, bad, other], "approved")
    assert refused.value.untagged_page_ids == [bad]  # names only the page that needs work
    assert staging.counts() == {"staged": 3, "approved": 0, "rejected": 0}
    staged_sections = {s.status for p in (good, other) for s in staging.get_page(p).sections}  # type: ignore[union-attr]
    assert staged_sections == {"staged"}


def test_approving_a_section_of_an_untagged_page_is_refused(staging: Staging) -> None:
    page_id = staging.stage(fetched(f"{BASE}/a", article("Water", numbered("w", 60))))
    section_id = staging.get_page(page_id).sections[0].id  # type: ignore[union-attr]
    with pytest.raises(ApprovalRefused) as refused:
        staging.set_section_status([section_id], "approved")
    assert refused.value.untagged_page_ids == [page_id]  # the message names the page, not the section
    assert staging.get_page(page_id).sections[0].status == "staged"  # type: ignore[union-attr]

    tag(staging, page_id)
    staging.set_section_status([section_id], "approved")
    assert staging.get_page(page_id).sections[0].status == "approved"  # type: ignore[union-attr]


def test_an_unknown_license_is_refused_without_the_confirm_and_allowed_with_it(staging: Staging) -> None:
    page_id = staging.stage(fetched(f"{BASE}/a", article("Water", numbered("w", 60))))
    section_id = staging.get_page(page_id).sections[0].id  # type: ignore[union-attr]
    tag(staging, page_id, license="unknown")

    with pytest.raises(ApprovalRefused) as refused:
        staging.set_page_status([page_id], "approved")
    assert refused.value.reason == "unknown_license" and refused.value.unknown_license_page_ids == [page_id]
    with pytest.raises(ApprovalRefused):
        staging.set_section_status([section_id], "approved")
    assert staging.counts()["approved"] == 0

    staging.set_page_status([page_id], "approved", confirm_unknown_license=True)
    assert staging.get_page(page_id).status == "approved"  # type: ignore[union-attr]
    staging.set_page_status([page_id], "staged")
    staging.set_section_status([section_id], "approved", confirm_unknown_license=True)
    assert staging.get_page(page_id).sections[0].status == "approved"  # type: ignore[union-attr]


def test_reject_and_back_to_staged_never_need_tags(staging: Staging) -> None:
    page_id = staging.stage(fetched(f"{BASE}/a", article("Water", numbered("w", 60))))
    section_id = staging.get_page(page_id).sections[0].id  # type: ignore[union-attr]
    unknown = staging.stage(fetched(f"{BASE}/u", article("Unknown", numbered("u", 60))))
    tag(staging, unknown, license="unknown")

    staging.set_page_status([page_id, unknown], "rejected")
    assert staging.counts() == {"staged": 0, "approved": 0, "rejected": 2}
    staging.set_page_status([page_id, unknown], "staged")
    staging.set_section_status([section_id], "rejected")
    staging.set_section_status([section_id], "staged")
    assert staging.counts() == {"staged": 2, "approved": 0, "rejected": 0}


def test_a_ready_gov_page_is_prefilled_from_its_preset(staging: Staging) -> None:
    page_id = staging.stage(fetched("https://www.ready.gov/drought", DROUGHT))
    detail = staging.get_page(page_id)
    assert detail is not None
    assert (detail.topics, detail.license, detail.safety_tags) == (["disaster-prep"], "public-domain", [])
    assert detail.tags_from_preset is True
    staging.set_page_status([page_id], "approved")  # and a preset is enough to pass the gate


def test_a_page_from_another_host_gets_no_tags(staging: Staging) -> None:
    page_id = staging.stage(fetched(f"{BASE}/a", article("Water", numbered("w", 60))))
    near_miss = staging.stage(fetched("https://ready.gov/other", article("Other", numbered("o", 60))))  # not an exact host match
    for page in (staging.get_page(page_id), staging.get_page(near_miss)):
        assert page is not None
        assert (page.topics, page.license, page.safety_tags, page.tags_from_preset) == ([], None, [], False)


def test_a_preset_can_be_passed_in_and_matches_the_host_exactly(tmp_path: Path) -> None:
    preset = Preset("www.example.com", ["fire"], "cc-by", ["community-advice"])
    staging = Staging(tmp_path / "p.db", presets={preset.host: preset})
    page_id = staging.stage(fetched("https://WWW.Example.com:8443/a", article("Fire", numbered("f", 60))))
    detail = staging.get_page(page_id)
    assert detail is not None
    assert (detail.topics, detail.license, detail.safety_tags) == (["fire"], "cc-by", ["community-advice"])


def test_saving_tags_clears_the_from_preset_mark(staging: Staging) -> None:
    page_id = staging.stage(fetched("https://www.ready.gov/drought", DROUGHT))
    staging.set_page_tags([page_id], ["disaster-prep"], "public-domain", [])  # the same words, but now a person's call
    detail = staging.get_page(page_id)
    assert detail is not None and detail.tags_from_preset is False


def test_restaging_changed_content_keeps_the_users_tags_and_a_preset_never_overwrites_them(staging: Staging) -> None:
    page_id = staging.stage(fetched("https://www.ready.gov/drought", DROUGHT))
    staging.set_page_tags([page_id], ["water", "first-aid"], "cc-by", ["medical-verify"])  # not what the preset says
    changed = DROUGHT.replace("Before a Drought", "Before a Dry Spell")

    assert staging.stage(fetched("https://www.ready.gov/drought", changed)) == page_id
    detail = staging.get_page(page_id)
    assert detail is not None
    assert "Before a Dry Spell" in detail.markdown  # the text did change
    assert detail.status == "staged"
    assert (detail.topics, detail.license, detail.safety_tags) == (["water", "first-aid"], "cc-by", ["medical-verify"])
    assert detail.tags_from_preset is False


def test_list_pages_filters_by_topic_license_and_untagged(staging: Staging) -> None:
    water = staging.stage(fetched(f"{BASE}/w", article("Water", numbered("w", 60))))
    fire = staging.stage(fetched(f"{BASE}/f", article("Fire", numbered("f", 60))))
    bare = staging.stage(fetched(f"{BASE}/b", article("Bare", numbered("b", 60))))
    half = staging.stage(fetched(f"{BASE}/h", article("Half", numbered("h", 60))))
    staging.set_page_tags([water], ["water", "food"], "cc-by", [])
    staging.set_page_tags([fire], ["fire"], "unknown", [])
    staging.set_page_tags([half], ["fire"], None, [])

    assert [p.id for p in staging.list_pages(topic="fire")] == [fire, half]
    assert [p.id for p in staging.list_pages(topic="food")] == [water]  # one of several topics
    assert [p.id for p in staging.list_pages(license="unknown")] == [fire]
    assert [p.id for p in staging.list_pages(untagged=True)] == [bare, half]
    assert [p.id for p in staging.list_pages(topic="fire", untagged=True)] == [half]
    assert staging.list_pages(topic="radio") == []


# --- taking tags away after approval ------------------------------------------------------------------


def approved_page(staging: Staging, slug: str, *, topics: list[str], license: str) -> int:
    page_id = staging.stage(fetched(f"{BASE}/{slug}", article(slug.title(), numbered(slug, 60))))
    staging.set_page_tags([page_id], topics, license, [])
    staging.set_page_status([page_id], "approved", confirm_unknown_license=license == "unknown")
    return page_id


def statuses(staging: Staging, page_id: int) -> tuple[str, set[str]]:
    detail = staging.get_page(page_id)
    assert detail is not None
    return detail.status, {s.status for s in detail.sections}


def test_clearing_the_tags_of_an_approved_page_sends_it_and_its_sections_back_to_staged(staging: Staging) -> None:
    # The walk-around this closes: approve an unknown-license page with a confirm, then remove its tags.
    page_id = approved_page(staging, "a", topics=["water"], license="unknown")
    assert statuses(staging, page_id) == ("approved", {"approved"})

    assert staging.set_page_tags([page_id], [], None, []) == [page_id]

    assert statuses(staging, page_id) == ("staged", {"staged"})
    assert staging.counts() == {"staged": 1, "approved": 0, "rejected": 0}


@pytest.mark.parametrize(("topics", "license"), [([], "cc-by"), (["water"], None)])
def test_losing_either_the_topic_or_the_license_unapproves(staging: Staging, topics: list[str], license: str | None) -> None:
    page_id = approved_page(staging, "a", topics=["water"], license="cc-by")
    assert staging.set_page_tags([page_id], topics, license, []) == [page_id]
    assert statuses(staging, page_id) == ("staged", {"staged"})


def test_a_page_with_only_one_approved_section_is_unapproved_too(staging: Staging) -> None:
    page_id = staging.stage(fetched(f"{BASE}/a", (FIXTURES / "ready_gov_drought.html").read_text(encoding="utf-8").replace("ready.gov", "example.com")))
    staging.set_page_tags([page_id], ["water"], "cc-by", [])
    section_ids = [s.id for s in staging.get_page(page_id).sections]  # type: ignore[union-attr]
    staging.set_section_status(section_ids[1:2], "approved")
    assert staging.get_page(page_id).status == "staged"  # type: ignore[union-attr]  # the page itself was never approved

    assert staging.set_page_tags([page_id], [], None, []) == [page_id]
    assert {s.status for s in staging.get_page(page_id).sections} == {"staged"}  # type: ignore[union-attr]


def test_switching_an_approved_page_to_unknown_moves_it_back_and_it_needs_the_confirm_again(staging: Staging) -> None:
    page_id = approved_page(staging, "a", topics=["water"], license="public-domain")

    assert staging.set_page_tags([page_id], ["water"], "unknown", []) == [page_id]
    assert statuses(staging, page_id) == ("staged", {"staged"})

    with pytest.raises(ApprovalRefused):
        staging.set_page_status([page_id], "approved")
    staging.set_page_status([page_id], "approved", confirm_unknown_license=True)
    assert statuses(staging, page_id) == ("approved", {"approved"})


def test_saving_an_already_confirmed_unknown_license_again_keeps_the_approval(staging: Staging) -> None:
    page_id = approved_page(staging, "a", topics=["water"], license="unknown")  # confirmed at approval
    assert staging.set_page_tags([page_id], ["water", "fire"], "unknown", ["historical"]) == []  # not a new decision
    assert statuses(staging, page_id) == ("approved", {"approved"})


def test_switching_between_known_licenses_keeps_the_approval(staging: Staging) -> None:
    page_id = approved_page(staging, "a", topics=["water"], license="public-domain")
    assert staging.set_page_tags([page_id], ["water"], "cc-by", []) == []
    assert statuses(staging, page_id) == ("approved", {"approved"})


def test_removing_one_of_two_topics_keeps_the_approval(staging: Staging) -> None:
    page_id = approved_page(staging, "a", topics=["water", "fire"], license="cc-by")
    assert staging.set_page_tags([page_id], ["fire"], "cc-by", []) == []
    assert statuses(staging, page_id) == ("approved", {"approved"})


def test_bulk_tagging_moves_back_only_the_approved_pages_that_fail(staging: Staging) -> None:
    approved_a = approved_page(staging, "a", topics=["water"], license="public-domain")
    approved_b = approved_page(staging, "b", topics=["water"], license="unknown")  # was confirmed
    rejected = staging.stage(fetched(f"{BASE}/r", article("R", numbered("r", 60))))
    staged = staging.stage(fetched(f"{BASE}/s", article("S", numbered("s", 60))))
    tag(staging, rejected, staged)
    staging.set_page_status([rejected], "rejected")

    # Everything is set to "fire, unknown": that is a new decision for a, no change of license for b.
    moved = staging.set_page_tags([approved_a, approved_b, rejected, staged], ["fire"], "unknown", [])

    assert moved == [approved_a]
    assert statuses(staging, approved_a) == ("staged", {"staged"})
    assert statuses(staging, approved_b) == ("approved", {"approved"})
    assert statuses(staging, rejected) == ("rejected", {"rejected"})  # rejected stays rejected
    assert statuses(staging, staged) == ("staged", {"staged"})

    # And clearing all of them: only the one still approved is reported.
    assert staging.set_page_tags([approved_a, approved_b, rejected, staged], [], None, []) == [approved_b]
    assert statuses(staging, rejected) == ("rejected", {"rejected"})


def test_invalid_tags_change_nothing_not_even_an_approval(staging: Staging) -> None:
    page_id = approved_page(staging, "a", topics=["water"], license="cc-by")
    with pytest.raises(TagError):
        staging.set_page_tags([page_id], ["wter"], None, [])
    assert statuses(staging, page_id) == ("approved", {"approved"})


# --- the crawl job ------------------------------------------------------------------------------------


def test_job_that_hits_a_403_ends_blocked_with_the_reason_and_keeps_page_one(staging: Staging) -> None:
    routes = {"/": html("/p2", "/p3"), "/p2": httpx.Response(403, text="no"), "/p3": html()}
    job_id = run_crawl_job(staging, f"{BASE}/", 5, 2, fetcher_factory=lambda cache: make(routes, cache=cache)[0])

    job = staging.job(job_id)
    assert job is not None
    assert job.status == "blocked"
    assert "403" in job.message
    assert job.finished_at is not None
    assert [(e.kind, e.url) for e in job.events] == [("fetched", f"{BASE}/"), ("blocked", f"{BASE}/p2")]
    assert "403" in job.events[1].reason
    pages = staging.list_pages(job_id=job_id)
    assert [p.url for p in pages] == [f"{BASE}/"]  # page 3 was never reached: a block ends the crawl


def test_job_that_finishes_is_done_and_logs_skips(staging: Staging) -> None:
    routes = {"/": html("/p2", "/missing"), "/p2": html(title="Second")}
    job_id = run_crawl_job(staging, f"{BASE}/", 5, 2, fetcher_factory=lambda cache: make(routes, cache=cache)[0])

    job = staging.job(job_id)
    assert job is not None
    assert (job.status, job.message) == ("done", "")
    assert [e.kind for e in job.events] == ["fetched", "fetched", "skipped"]
    assert job.events[2].reason == "HTTP 404"
    assert [p.title for p in staging.list_pages(job_id=job_id)] == ["A page", "Second"]


def test_a_second_job_makes_no_requests_for_staged_pages(staging: Staging) -> None:
    routes = {"/": html("/p2"), "/p2": html()}
    run_crawl_job(staging, f"{BASE}/", 5, 2, fetcher_factory=lambda cache: make(routes, cache=cache)[0])

    sites = []

    def factory(cache):  # type: ignore[no-untyped-def]
        fetcher, site, _ = make(routes, cache=cache)
        sites.append(site)
        return fetcher

    shown: list[bool] = []
    job_id = run_crawl_job(staging, f"{BASE}/", 5, 2, fetcher_factory=factory, progress=lambda _e, staged: shown.append(staged))
    assert sites[0].paths(include_robots=True) == []
    assert shown == [True, True]
    job = staging.job(job_id)
    assert job is not None and job.status == "done"
    assert [e.reason for e in job.events] == [ALREADY_STAGED, ALREADY_STAGED]


def test_a_crash_ends_the_job_as_failed_with_the_error_text(staging: Staging) -> None:
    class Broken:
        def __enter__(self) -> "Broken":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def crawl(self, *_: object, **__: object) -> None:
            raise RuntimeError("disk on fire")

    job_id = run_crawl_job(staging, f"{BASE}/", 5, 2, fetcher_factory=lambda cache: Broken())  # type: ignore[arg-type,return-value]
    job = staging.job(job_id)
    assert job is not None
    assert job.status == "failed"
    assert job.message == "RuntimeError: disk on fire"
    assert job.finished_at is not None


# --- the command line ---------------------------------------------------------------------------------


def test_picker_list_prints_pages_flags_and_counts(
    staging: Staging, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The CLI opens config.PICKER_STAGING_DIR / picker.db, so give it a real database there.
    cli_dir = staging.path.parent / "cli-staging"
    monkeypatch.setattr(config, "PICKER_STAGING_DIR", cli_dir)
    cli_staging = Staging(cli_dir / staging_module.DB_NAME)
    body = article("Water", numbered("w", 60))
    cli_staging.stage(fetched(f"{BASE}/a", body))
    second = cli_staging.stage(fetched(f"{BASE}/b", body))
    tag(cli_staging, second)  # approving needs tags since feature 5
    cli_staging.set_page_status([second], "approved")

    monkeypatch.setattr(sys, "argv", ["rag", "picker-list"])
    cli.main()
    out = capsys.readouterr().out
    assert f"{BASE}/a" in out and f"{BASE}/b" in out
    assert "dup of 1" in out
    assert out.strip().splitlines()[-1] == "staged 1, approved 1, rejected 0"

    monkeypatch.setattr(sys, "argv", ["rag", "picker-list", "--status", "approved", "--search", "/b"])
    cli.main()
    filtered = capsys.readouterr().out
    assert f"{BASE}/b" in filtered and f"{BASE}/a" not in filtered
