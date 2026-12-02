"""Export writes only approved sections to the corpus folder, and only ever touches what it wrote.

Every folder here is under tmp_path and nothing touches the network or the configured folders.
"""

import hashlib
import json
import re
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from survival_rag import cli, config
from survival_rag.picker import export as export_module
from survival_rag.picker.export import (
    INDEX_NAME,
    MANIFEST_NAME,
    ExportError,
    ExportMode,
    UnsafePath,
    _inside,
    export_corpus,
    normalize_url,
)
from survival_rag.picker.fetch import FetchedPage
from survival_rag.picker.staging import Staging, content_hash

BASE = "https://www.example.com"
PICKER_PACKAGE = Path(__file__).parents[1] / "src" / "survival_rag" / "picker"


def page_html(title: str = "Water", boil: str = "Boil it for one full minute at a rolling boil before drinking.") -> str:
    return (
        f"<html><head><title>{title}</title></head><body><main><h1>{title}</h1>"
        "<p>Intro words about water in an emergency.</p>"
        f"<h2>Boiling</h2><p>{boil}</p>"
        "<h2>Storing</h2><p>Keep it in clean food grade containers away from sunlight.</p>"
        "</main></body></html>"
    )


@pytest.fixture(autouse=True)
def keep_out_of_the_real_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The configured folders point into tmp_path, and a test that creates them fails: every test here
    must pass its own corpus folder."""
    staging_dir, corpus_dir = tmp_path / "configured-staging", tmp_path / "configured-corpus"
    monkeypatch.setattr(config, "PICKER_STAGING_DIR", staging_dir)
    monkeypatch.setattr(config, "PICKER_CORPUS_DIR", corpus_dir)
    yield
    assert not staging_dir.exists() and not corpus_dir.exists(), "a test wrote into a configured folder"


@pytest.fixture
def staging(tmp_path: Path) -> Staging:
    return Staging(tmp_path / "db" / "picker.db", presets={})


@pytest.fixture
def corpus(tmp_path: Path) -> Path:
    return tmp_path / "corpus"  # not created: export must make it only when it has something to write


def fetched(url: str, html: str) -> FetchedPage:
    return FetchedPage(
        url=url, final_url=url, status=200, content_type="text/html; charset=utf-8", headers={},
        html=html, size=len(html.encode()), fetched_at=datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
    )  # fmt: skip


def add_page(staging: Staging, url: str = f"{BASE}/water", html: str | None = None, *, tagged: bool = True) -> int:
    page_id = staging.stage(fetched(url, html or page_html()))
    if tagged:
        staging.set_page_tags([page_id], ["water", "first-aid"], "public-domain", ["medical-verify"])
    return page_id


def approved_page(staging: Staging, url: str = f"{BASE}/water", html: str | None = None) -> int:
    page_id = add_page(staging, url, html)
    staging.set_page_status([page_id], "approved")
    return page_id


def section_ids(staging: Staging, page_id: int) -> dict[str | None, int]:
    page = staging.get_page(page_id)
    assert page is not None
    return {s.heading: s.id for s in page.sections}


def split_file(path: Path) -> tuple[dict[str, object], str]:
    """The front matter, each value parsed as JSON, and the body."""
    text = path.read_text(encoding="utf-8")
    lines = text.split("\n")
    assert lines[0] == "---"
    end = lines.index("---", 1)
    fields: dict[str, object] = {}
    for line in lines[1:end]:
        key, _, value = line.partition(": ")
        fields[key] = json.loads(value)
    return fields, "\n".join(lines[end + 1 :])


def id8(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:8]


def files_under(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def paths(items: list[export_module.ExportItem]) -> list[str]:
    return [item.path for item in items]


# --- what is exported ------------------------------------------------------------------------------


def test_nothing_approved_writes_nothing_and_does_not_create_the_folder(staging: Staging, corpus: Path) -> None:
    staged = add_page(staging, f"{BASE}/staged")
    rejected = add_page(staging, f"{BASE}/rejected")
    staging.set_page_status([rejected], "rejected")
    add_page(staging, f"{BASE}/untagged", tagged=False)
    assert staged and rejected

    report = export_corpus(staging, corpus)

    assert not corpus.exists()
    assert report.written == report.unchanged == report.removed == report.kept == report.skipped == []


def test_page_mode_writes_one_file_with_only_the_approved_sections_in_order(staging: Staging, corpus: Path) -> None:
    page_id = add_page(staging, f"{BASE}/water")
    ids = section_ids(staging, page_id)
    staging.set_section_status([ids["Storing"], ids["Boiling"]], "approved")  # ticked out of order on purpose

    report = export_corpus(staging, corpus)

    name = f"www-example-com/water-{id8(f'{BASE}/water')}.md"
    assert paths(report.written) == [name, INDEX_NAME]
    fields, body = split_file(corpus / name)
    assert fields == {
        "source_url": f"{BASE}/water",
        "title": "Water",
        "date_fetched": "2026-12-01",
        "license": "public-domain",
        "topic": ["water", "first-aid"],
        "safety_tags": ["medical-verify"],
        "content_hash": content_hash(body.strip("\n")),
        "section_title": None,
    }
    assert body.index("## Boiling") < body.index("## Storing")
    assert "Intro words" not in body  # the intro was not approved
    assert body.endswith("sunlight.\n")


def test_a_fully_approved_page_includes_the_intro(staging: Staging, corpus: Path) -> None:
    approved_page(staging)
    export_corpus(staging, corpus)
    (name,) = [n for n in files_under(corpus) if n.endswith(".md")]
    _, body = split_file(corpus / name)
    assert body.startswith("\nIntro words about water") or body.startswith("Intro words about water")
    assert body.index("Intro words") < body.index("## Boiling")


def test_section_mode_writes_one_file_per_approved_section_with_its_title(staging: Staging, corpus: Path) -> None:
    approved_page(staging, f"{BASE}/water")
    export_corpus(staging, corpus, per="section")

    stem = f"www-example-com/water-{id8(f'{BASE}/water')}"
    assert sorted(n for n in files_under(corpus) if n.endswith(".md")) == [
        f"{stem}--0-intro.md",
        f"{stem}--1-boiling.md",
        f"{stem}--2-storing.md",
    ]
    intro, _ = split_file(corpus / f"{stem}--0-intro.md")
    boiling, body = split_file(corpus / f"{stem}--1-boiling.md")
    assert intro["section_title"] is None
    assert boiling["section_title"] == "Boiling"
    assert boiling["content_hash"] == content_hash(body.strip("\n"))
    assert "Storing" not in body


def test_rejected_sections_of_a_page_are_not_written(staging: Staging, corpus: Path) -> None:
    page_id = add_page(staging)
    ids = section_ids(staging, page_id)
    staging.set_section_status([ids["Boiling"]], "approved")
    staging.set_section_status([ids["Storing"]], "rejected")
    export_corpus(staging, corpus, per="section")
    names = [n for n in files_under(corpus) if n.endswith(".md")]
    assert len(names) == 1 and "boiling" in names[0]


def test_an_unknown_license_is_exported_because_approving_it_took_the_confirm(staging: Staging, corpus: Path) -> None:
    page_id = add_page(staging)
    staging.set_page_tags([page_id], ["water"], "unknown", [])
    staging.set_page_status([page_id], "approved", confirm_unknown_license=True)
    export_corpus(staging, corpus)
    (name,) = [n for n in files_under(corpus) if n.endswith(".md")]
    assert split_file(corpus / name)[0]["license"] == "unknown"


def test_a_page_approved_without_tags_through_sql_is_skipped_and_reported(staging: Staging, corpus: Path) -> None:
    good = approved_page(staging, f"{BASE}/good")
    bad = add_page(staging, f"{BASE}/bad", tagged=False)
    with sqlite3.connect(staging.path) as conn:  # around staging's own gate, as a bug or a hand edit would
        conn.execute("UPDATE pages SET status = 'approved' WHERE id = ?", (bad,))
        conn.execute("UPDATE sections SET status = 'approved' WHERE page_id = ?", (bad,))
    conn.close()

    report = export_corpus(staging, corpus)

    assert good
    assert paths(report.skipped) == [f"{BASE}/bad"]
    assert "topic and a license" in report.skipped[0].reason
    assert not any("bad" in n for n in files_under(corpus))


def test_a_license_outside_the_vocabulary_is_skipped(staging: Staging, corpus: Path) -> None:
    page_id = approved_page(staging)
    with sqlite3.connect(staging.path) as conn:
        conn.execute("UPDATE pages SET license = 'free-for-all' WHERE id = ?", (page_id,))
    conn.close()
    report = export_corpus(staging, corpus)
    assert len(report.skipped) == 1 and not corpus.exists()


# --- front matter ----------------------------------------------------------------------------------

HOSTILE_TITLES = [
    'He said "stop": here\\there',
    "line one\nline two\n---\nfake: injected",
    "---",
    "key: value # not a comment",
    "unicode \u2028 line \u2029 sep \u0085 nel \ufeff bom and an emoji \U0001f600",
    "- [brackets] {braces} & *anchors* !tags |pipes| >folds<",
]


@pytest.mark.parametrize("title", HOSTILE_TITLES)
def test_a_hostile_title_round_trips_and_cannot_break_the_front_matter(
    staging: Staging, corpus: Path, title: str
) -> None:
    page_id = approved_page(staging)
    with sqlite3.connect(staging.path) as conn:
        conn.execute("UPDATE pages SET title = ? WHERE id = ?", (title, page_id))
    conn.close()

    export_corpus(staging, corpus)

    (name,) = [n for n in files_under(corpus) if n.endswith(".md")]
    fields, body = split_file(corpus / name)
    assert fields["title"] == title
    assert list(fields) == [
        "source_url", "title", "date_fetched", "license", "topic", "safety_tags", "content_hash", "section_title",
    ]  # fmt: skip
    assert "## Boiling" in body  # the injected "---" did not swallow the body
    # A real YAML parser agrees with the JSON reading, when one happens to be installed.
    yaml = pytest.importorskip("yaml")
    text = (corpus / name).read_text(encoding="utf-8")
    front = text.split("\n---\n", 1)[0].removeprefix("---\n")
    assert yaml.safe_load(front)["title"] == title


# --- file names ------------------------------------------------------------------------------------


def test_the_name_comes_from_the_url_and_is_the_same_for_equal_addresses() -> None:
    assert normalize_url("HTTPS://WWW.Example.COM:443/Water?a=1#top") == "https://www.example.com/Water?a=1"  # the path keeps its case: servers tell /Water from /water
    assert normalize_url("https://www.example.com") == "https://www.example.com/"


def test_two_real_names(staging: Staging, corpus: Path) -> None:
    approved_page(staging, "https://www.ready.gov/drought")
    approved_page(staging, f"{BASE}/Guides/Water%20Storage.html?x=1#frag")
    export_corpus(staging, corpus)
    names = sorted(n for n in files_under(corpus) if n.endswith(".md"))
    assert names == [
        f"www-example-com/guides-water-storage-html-{id8(f'{BASE}/Guides/Water%20Storage.html?x=1')}.md",
        f"www-ready-gov/drought-{id8('https://www.ready.gov/drought')}.md",
    ]


def test_the_name_does_not_change_when_the_text_changes_on_a_recrawl(staging: Staging, corpus: Path) -> None:
    url = f"{BASE}/water"
    page_id = approved_page(staging, url)
    export_corpus(staging, corpus)
    (name,) = [n for n in files_under(corpus) if n.endswith(".md")]
    old_fields, old_body = split_file(corpus / name)

    staging.stage(fetched(url, page_html(boil="Boil it for three full minutes at altitude, then let it cool.")))
    assert staging.get_page(page_id).status == "staged"  # type: ignore[union-attr]
    staging.set_page_status([page_id], "approved")
    report = export_corpus(staging, corpus)

    assert [n for n in files_under(corpus) if n.endswith(".md")] == [name]
    new_fields, new_body = split_file(corpus / name)
    assert "three full minutes" in new_body and "three full minutes" not in old_body
    assert new_fields["content_hash"] != old_fields["content_hash"]
    assert paths(report.written) == [name, INDEX_NAME]


HOSTILE_URLS = [
    f"{BASE}/../../outside",
    f"{BASE}/%2e%2e/%2e%2e/outside",
    f"{BASE}/%252e%252e/outside",
    f"{BASE}/a\\..\\..\\outside",
    f"{BASE}/C:/Windows/system32",
    f"{BASE}/C:\\Windows\\system32",
    f"{BASE}/" + "very-long-segment-" * 40,
    f"{BASE}/" + "/".join(["long"] * 100),
    f"{BASE}/caf\u00e9/\u65e5\u672c\u8a9e/\u0645\u0631\u062d\u0628\u0627",
    f"{BASE}/trailing.dot./and..",
    f"{BASE}/with%00null%0d%0aline",
    "https://\u00fcber.example.com/x",
    "https://xn--bcher-kva.example/x",
    "https://[::1]/x",
    "https://127.0.0.1:8080/x",
    f"{BASE}/?q=../../x",
    f"{BASE}/",
]


@pytest.mark.parametrize("per", ["page", "section"])
def test_hostile_urls_stay_inside_the_corpus_folder_with_safe_names(
    staging: Staging, tmp_path: Path, per: ExportMode
) -> None:
    corpus = tmp_path / "work" / "corpus"
    for url in HOSTILE_URLS:
        approved_page(staging, url)

    export_corpus(staging, corpus, per=per)

    # Nothing next to the corpus folder, and nothing above it, was created.
    assert sorted(p.name for p in (tmp_path / "work").iterdir()) == ["corpus"]
    assert not (tmp_path / "outside").exists()
    written = files_under(corpus)
    md_files = [n for n in written if n.endswith(".md")]
    assert len(md_files) == len(HOSTILE_URLS) * (1 if per == "page" else 3)
    for name in md_files:
        assert re.fullmatch(r"[a-z0-9-]+/[a-z0-9-]+\.md", name), name
        assert all(len(part) <= 140 for part in name.split("/"))
        # The real corpus folder (M:\AI\Bots\survival-rag\corpus\) is 35 characters; Windows stops at 260.
        assert 35 + len(name) < 260 - 20
    assert set(written) == set(md_files) | {INDEX_NAME, MANIFEST_NAME}


@pytest.mark.parametrize("name", ["con", "nul", "aux", "prn", "com1", "lpt9", "CON", "NUL"])
def test_windows_reserved_names_cannot_come_out_as_a_folder_or_file(
    staging: Staging, corpus: Path, name: str
) -> None:
    approved_page(staging, f"http://{name}/{name}")  # a host and a path both called the reserved word
    approved_page(staging, f"{BASE}/{name}")
    export_corpus(staging, corpus)
    reserved = {"con", "prn", "aux", "nul", *(f"com{n}" for n in range(1, 10)), *(f"lpt{n}" for n in range(1, 10))}
    for written in files_under(corpus):
        for part in written.split("/"):
            assert part.split(".")[0].lower() not in reserved, written
            assert not part.endswith((".", " ")), written


def test_a_forced_bad_path_raises_before_anything_is_written(
    staging: Staging, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    approved_page(staging)
    corpus = tmp_path / "work" / "corpus"
    monkeypatch.setattr(export_module, "_host_folder", lambda url: "../escaped")
    with pytest.raises(UnsafePath):
        export_corpus(staging, corpus)
    assert not (tmp_path / "work").exists()


@pytest.mark.parametrize("relative", ["..", "../x", "a/../../x", "/etc/x", "C:/x", "C:\\x", "\\\\server\\share\\x", "", "."])
def test_the_path_check_refuses_anything_outside_the_folder(tmp_path: Path, relative: str) -> None:
    root = (tmp_path / "corpus").resolve()
    with pytest.raises(UnsafePath):
        _inside(root, relative)


def test_a_manifest_that_points_outside_the_folder_stops_the_export_before_deleting(
    staging: Staging, tmp_path: Path
) -> None:
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    (corpus / MANIFEST_NAME).write_text(
        json.dumps({"version": 1, "files": {"../victim.txt": hashlib.sha256(b"keep me").hexdigest()}})
    )
    with pytest.raises(UnsafePath):
        export_corpus(staging, corpus)
    assert victim.read_text() == "keep me"


def test_a_manifest_that_cannot_be_read_stops_the_export(staging: Staging, corpus: Path) -> None:
    approved_page(staging)
    corpus.mkdir()
    (corpus / MANIFEST_NAME).write_text("{not json")
    with pytest.raises(ExportError):
        export_corpus(staging, corpus)
    assert [p.name for p in corpus.iterdir()] == [MANIFEST_NAME]


# --- running it again -------------------------------------------------------------------------------


def test_the_second_run_writes_nothing_and_reports_every_file_unchanged(staging: Staging, corpus: Path) -> None:
    approved_page(staging, f"{BASE}/a")
    approved_page(staging, f"{BASE}/b")
    first = export_corpus(staging, corpus)
    before = files_under(corpus)
    stamps = {p: p.stat().st_mtime_ns for p in corpus.rglob("*") if p.is_file()}

    second = export_corpus(staging, corpus)

    assert paths(second.unchanged) == paths(first.written)
    assert second.written == second.removed == second.kept == second.skipped == []
    assert files_under(corpus) == before
    assert {p: p.stat().st_mtime_ns for p in corpus.rglob("*") if p.is_file()} == stamps  # not even rewritten


def test_a_crash_while_swapping_a_file_in_leaves_the_old_file_and_no_temp_file(
    staging: Staging, corpus: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = f"{BASE}/water"
    page_id = approved_page(staging, url)
    export_corpus(staging, corpus)
    before = files_under(corpus)
    staging.stage(fetched(url, page_html(boil="Boil it for three full minutes at altitude, then cool it.")))
    staging.set_page_status([page_id], "approved")

    def crash(source: str, target: str) -> None:
        raise OSError("disk went away")

    monkeypatch.setattr(export_module.os, "replace", crash)
    with pytest.raises(OSError, match="disk went away"):
        export_corpus(staging, corpus)

    assert files_under(corpus) == before  # the old bytes, and no half written or temp file
    assert not list(corpus.rglob("*.tmp"))


# --- undo and removal -------------------------------------------------------------------------------


def test_unapproving_a_page_removes_only_its_file_and_leaves_foreign_files(staging: Staging, corpus: Path) -> None:
    keep = approved_page(staging, f"{BASE}/keep")
    drop = approved_page(staging, f"{BASE}/drop")
    export_corpus(staging, corpus)
    foreign = corpus / "www-example-com" / "my-own-notes.md"
    foreign.write_text("mine")
    loose = corpus / "readme.txt"
    loose.write_text("also mine")
    staging.set_page_status([drop], "staged")

    report = export_corpus(staging, corpus)

    assert paths(report.removed) == [f"www-example-com/drop-{id8(f'{BASE}/drop')}.md"]
    assert foreign.read_text() == "mine" and loose.read_text() == "also mine"
    assert (corpus / f"www-example-com/keep-{id8(f'{BASE}/keep')}.md").exists()
    assert not (corpus / f"www-example-com/drop-{id8(f'{BASE}/drop')}.md").exists()
    assert keep


def test_removing_the_last_file_of_a_host_removes_its_empty_folder_but_not_the_corpus_folder(
    staging: Staging, corpus: Path
) -> None:
    page_id = approved_page(staging)
    export_corpus(staging, corpus)
    staging.set_page_status([page_id], "rejected")
    report = export_corpus(staging, corpus)
    assert len(report.removed) == 2  # the page file and index.jsonl, which has nothing left to list
    assert corpus.exists() and list(corpus.iterdir()) == []


def test_a_file_edited_by_hand_is_kept_and_reported_never_overwritten_or_deleted(
    staging: Staging, corpus: Path
) -> None:
    url = f"{BASE}/water"
    page_id = approved_page(staging, url)
    export_corpus(staging, corpus)
    (name,) = [n for n in files_under(corpus) if n.endswith(".md")]
    (corpus / name).write_text("my corrected version")

    # Still approved, text changed on a re-crawl: the picker has a newer version but must not overwrite.
    staging.stage(fetched(url, page_html(boil="Boil it for three full minutes at altitude, then cool it.")))
    staging.set_page_status([page_id], "approved")
    report = export_corpus(staging, corpus)
    assert paths(report.kept) == [name] and (corpus / name).read_text() == "my corrected version"
    assert name not in paths(report.written)

    # Un-approved: not deleted either.
    staging.set_page_status([page_id], "staged")
    report = export_corpus(staging, corpus)
    assert paths(report.kept) == [name] and paths(report.removed) == [INDEX_NAME]
    assert (corpus / name).read_text() == "my corrected version"

    # Same answer on every later run, until the file is put back or deleted by hand.
    assert paths(export_corpus(staging, corpus).kept) == [name]
    (corpus / name).unlink()
    assert export_corpus(staging, corpus).kept == []


def test_a_file_the_picker_did_not_write_is_not_overwritten_when_it_has_the_planned_name(
    staging: Staging, corpus: Path
) -> None:
    approved_page(staging)
    name = f"www-example-com/water-{id8(f'{BASE}/water')}.md"
    (corpus / "www-example-com").mkdir(parents=True)
    (corpus / name).write_text("someone else's file")

    report = export_corpus(staging, corpus)

    assert paths(report.skipped) == [name]
    assert (corpus / name).read_text() == "someone else's file"


def test_switching_from_page_to_section_mode_swaps_the_files(staging: Staging, corpus: Path) -> None:
    approved_page(staging)
    export_corpus(staging, corpus, per="page")
    (page_file,) = [n for n in files_under(corpus) if n.endswith(".md")]

    report = export_corpus(staging, corpus, per="section")

    assert paths(report.removed) == [page_file]
    after = [n for n in files_under(corpus) if n.endswith(".md")]
    assert len(after) == 3 and page_file not in after
    assert len(export_corpus(staging, corpus, per="section").unchanged) == 4  # three files and the index

    export_corpus(staging, corpus, per="page")
    assert [n for n in files_under(corpus) if n.endswith(".md")] == [page_file]


# --- the index --------------------------------------------------------------------------------------


def test_the_index_lists_exactly_the_exported_files_sorted_and_is_stable(staging: Staging, corpus: Path) -> None:
    approved_page(staging, f"{BASE}/zeta")
    approved_page(staging, "https://www.ready.gov/alpha")
    approved_page(staging, f"{BASE}/mid")
    export_corpus(staging, corpus)

    lines = (corpus / INDEX_NAME).read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines]
    md_files = sorted(n for n in files_under(corpus) if n.endswith(".md"))
    assert [row["path"] for row in rows] == md_files
    for row in rows:
        fields, body = split_file(corpus / row["path"])
        assert {k: v for k, v in row.items() if k != "path"} == fields
    first = (corpus / INDEX_NAME).read_bytes()
    stamp = (corpus / INDEX_NAME).stat().st_mtime_ns

    report = export_corpus(staging, corpus)

    assert INDEX_NAME in paths(report.unchanged)
    assert (corpus / INDEX_NAME).read_bytes() == first and (corpus / INDEX_NAME).stat().st_mtime_ns == stamp


def test_a_hostile_title_keeps_one_json_object_per_index_line(staging: Staging, corpus: Path) -> None:
    page_id = approved_page(staging)
    title = "a\u2028b\nc\u2029d"
    with sqlite3.connect(staging.path) as conn:
        conn.execute("UPDATE pages SET title = ? WHERE id = ?", (title, page_id))
    conn.close()
    export_corpus(staging, corpus)
    lines = (corpus / INDEX_NAME).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["title"] == title


def test_no_index_writes_none_and_removes_one_the_picker_wrote_before(staging: Staging, corpus: Path) -> None:
    approved_page(staging)
    export_corpus(staging, corpus)
    assert (corpus / INDEX_NAME).exists()

    report = export_corpus(staging, corpus, write_index=False)

    assert paths(report.removed) == [INDEX_NAME]
    assert not (corpus / INDEX_NAME).exists()


def test_the_manifest_lists_what_was_written_with_its_hash(staging: Staging, corpus: Path) -> None:
    approved_page(staging)
    export_corpus(staging, corpus)
    files = json.loads((corpus / MANIFEST_NAME).read_text(encoding="utf-8"))["files"]
    on_disk = files_under(corpus)
    assert set(files) == set(on_disk) - {MANIFEST_NAME}
    assert files == {name: hashlib.sha256(data).hexdigest() for name, data in on_disk.items() if name != MANIFEST_NAME}


# --- dry run ----------------------------------------------------------------------------------------


def test_a_dry_run_on_an_empty_corpus_creates_nothing(staging: Staging, corpus: Path) -> None:
    approved_page(staging)
    report = export_corpus(staging, corpus, dry_run=True)
    assert report.dry_run and len(report.written) == 2
    assert not corpus.exists()


def test_a_dry_run_reports_writes_removals_and_kept_files_but_changes_nothing(staging: Staging, corpus: Path) -> None:
    a = approved_page(staging, f"{BASE}/a")
    approved_page(staging, f"{BASE}/b")
    export_corpus(staging, corpus)
    edited = corpus / f"www-example-com/b-{id8(f'{BASE}/b')}.md"
    edited.write_text("by hand")
    staging.set_page_status([a], "staged")
    approved_page(staging, f"{BASE}/c")
    snapshot = {p.relative_to(corpus): (p.read_bytes(), p.stat().st_mtime_ns) for p in corpus.rglob("*") if p.is_file()}
    folders = sorted(p for p in corpus.rglob("*") if p.is_dir())

    report = export_corpus(staging, corpus, dry_run=True)

    assert [i.path.split("/")[-1].split("-")[0] for i in report.written] == ["c", "index.jsonl"]
    assert [i.path.split("/")[-1].split("-")[0] for i in report.removed] == ["a"]
    assert [i.path.split("/")[-1].split("-")[0] for i in report.kept] == ["b"]
    assert snapshot == {p.relative_to(corpus): (p.read_bytes(), p.stat().st_mtime_ns) for p in corpus.rglob("*") if p.is_file()}
    assert folders == sorted(p for p in corpus.rglob("*") if p.is_dir())
    real = export_corpus(staging, corpus)  # and the real run does what the preview said
    assert paths(real.written) == paths(report.written) and paths(real.removed) == paths(report.removed)


# --- the corpus folder belongs to export.py ---------------------------------------------------------


def test_only_export_py_names_the_corpus_folder_setting() -> None:
    users = sorted(
        path.name for path in PICKER_PACKAGE.rglob("*.py") if "PICKER_CORPUS_DIR" in path.read_text(encoding="utf-8")
    )
    assert users == ["export.py"]


# --- the command ------------------------------------------------------------------------------------


def test_the_command_prints_the_report_and_the_folder(
    staging: Staging, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    approved_page(staging)
    corpus = tmp_path / "cli-corpus"
    monkeypatch.setattr(config, "PICKER_STAGING_DIR", staging.path.parent)
    monkeypatch.setattr(config, "PICKER_CORPUS_DIR", corpus)

    monkeypatch.setattr(sys, "argv", ["rag", "picker-export", "--dry-run"])
    cli.main()
    out = capsys.readouterr().out
    assert "Dry run" in out and "written   www-example-com/water-" in out and f"Corpus folder: {corpus}" in out
    assert not corpus.exists()

    monkeypatch.setattr(sys, "argv", ["rag", "picker-export", "--per", "section", "--no-index"])
    cli.main()
    out = capsys.readouterr().out
    assert "written 3" in out and "index.jsonl" not in out
    assert len([n for n in files_under(corpus) if n.endswith(".md")]) == 3
