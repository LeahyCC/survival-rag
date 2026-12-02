"""Tags: the vocabulary, the approval rule and the site presets. Pure data and files under tmp_path, no database."""

from pathlib import Path

import pytest

from survival_rag import config
from survival_rag.picker import tags
from survival_rag.picker.tags import (
    ApprovalRefused,
    PageTags,
    PresetError,
    TagError,
    check_approval,
    load_presets,
    validate_tags,
    vocabulary,
)

TAGGED = PageTags(["water"], "public-domain")


# --- the vocabulary -----------------------------------------------------------------------------------


def test_the_topics_are_exactly_the_agreed_list() -> None:
    assert tags.TOPIC_IDS == (
        "water", "first-aid", "food", "shelter", "fire", "navigation", "weather",
        "radio", "power", "tools", "sanitation", "security", "disaster-prep", "other",
    )  # fmt: skip
    labels = {c.id: c.label for c in tags.TOPICS}
    assert labels["first-aid"] == "First aid"
    assert labels["disaster-prep"] == "Disaster prep"


def test_the_licenses_and_safety_tags_are_the_agreed_lists() -> None:
    assert tags.LICENSE_IDS == ("public-domain", "cc-by", "cc-by-sa", "non-commercial", "unknown")
    assert tags.SAFETY_TAG_IDS == ("medical-verify", "never-eat", "historical", "community-advice")
    labels = {c.id: c.label for c in tags.SAFETY_TAGS}
    assert labels == {
        "medical-verify": "Medical, verify",
        "never-eat": "Never eat on RAG advice",
        "historical": "Historical, pre-1930 source",
        "community-advice": "Community advice",
    }
    assert all(c.description for c in tags.SAFETY_TAGS)  # the page shows a line next to each


def test_vocabulary_is_plain_data_for_the_api() -> None:
    vocab = vocabulary()
    assert set(vocab) == {"topics", "licenses", "safety_tags"}
    assert [row["id"] for row in vocab["topics"]] == list(tags.TOPIC_IDS)
    assert all(set(row) == {"id", "label", "description"} for rows in vocab.values() for row in rows)
    for rows in vocab.values():
        assert len({row["id"] for row in rows}) == len(rows)  # no repeats


def test_validate_tags_accepts_vocabulary_and_puts_it_in_a_fixed_order() -> None:
    assert validate_tags(["fire", "water", "fire"], "cc-by", ["historical", "medical-verify"]) == (
        ["water", "fire"],
        "cc-by",
        ["medical-verify", "historical"],
    )
    assert validate_tags([], None, []) == ([], None, [])  # a half-filled form can be saved


@pytest.mark.parametrize(
    ("topics", "license", "safety", "named"),
    [
        (["wter"], "cc-by", [], "wter"),
        (["water"], "gpl", [], "gpl"),
        (["water"], "", [], "license"),
        (["water"], "cc-by", ["safe"], "safe"),
        (["Water"], "cc-by", [], "Water"),  # ids are lower case, exactly
    ],
)
def test_validate_tags_refuses_anything_outside_the_vocabulary(
    topics: list[str], license: str, safety: list[str], named: str
) -> None:
    with pytest.raises(TagError) as refused:
        validate_tags(topics, license, safety)
    assert named in str(refused.value)
    assert "Choose from" in str(refused.value)


# --- the approval rule --------------------------------------------------------------------------------


def test_a_page_with_a_topic_and_a_license_may_be_approved() -> None:
    check_approval({1: TAGGED, 2: PageTags(["fire", "water"], "non-commercial")})


@pytest.mark.parametrize("untagged", [PageTags(), PageTags(["water"], None), PageTags([], "cc-by")])
def test_a_page_missing_a_topic_or_a_license_is_refused_and_named(untagged: PageTags) -> None:
    with pytest.raises(ApprovalRefused) as refused:
        check_approval({1: TAGGED, 2: untagged, 3: TAGGED})
    assert refused.value.untagged_page_ids == [2]  # only the page that needs work is named
    assert refused.value.reason == "untagged"
    assert "#2" in str(refused.value)


def test_untagged_cannot_be_confirmed_away() -> None:
    with pytest.raises(ApprovalRefused):
        check_approval({1: PageTags()}, confirm_unknown_license=True)


def test_an_unknown_license_needs_the_explicit_confirm() -> None:
    unknown = PageTags(["water"], "unknown")
    with pytest.raises(ApprovalRefused) as refused:
        check_approval({1: TAGGED, 4: unknown})
    assert refused.value.reason == "unknown_license"
    assert refused.value.unknown_license_page_ids == [4]
    assert refused.value.untagged_page_ids == []
    assert "unknown" in str(refused.value) and "confirm" in str(refused.value)
    check_approval({1: TAGGED, 4: unknown}, confirm_unknown_license=True)


# --- presets ------------------------------------------------------------------------------------------


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "picker_presets.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_shipped_presets_file_is_valid_and_has_ready_gov() -> None:
    presets = load_presets(config.PICKER_PRESETS_FILE)
    ready = presets["www.ready.gov"]
    assert (ready.topics, ready.license, ready.safety_tags) == (["disaster-prep"], "public-domain", [])


def test_a_preset_is_read_with_every_field(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        '[[preset]]\nhost = "Example.ORG"\ntopics = ["fire", "water"]\nlicense = "cc-by-sa"\n'
        'safety_tags = ["community-advice"]\nnote = "ignored"\n',
    )
    preset = load_presets(path)["example.org"]  # hosts are compared in lower case
    assert (preset.topics, preset.license, preset.safety_tags) == (["water", "fire"], "cc-by-sa", ["community-advice"])


def test_a_missing_file_means_no_presets(tmp_path: Path) -> None:
    assert load_presets(tmp_path / "nothing.toml") == {}


@pytest.mark.parametrize(
    ("text", "must_say"),
    [
        ('[[preset]]\nhost = "a.org"\ntopics = ["wter"]\nlicense = "cc-by"\n', 'host "a.org"'),
        ('[[preset]]\nhost = "a.org"\ntopics = ["water"]\nlicense = "gpl"\n', "gpl"),
        ('[[preset]]\nhost = "a.org"\ntopics = ["water"]\nsafety_tags = ["safe"]\n', "safe"),
        ('[[preset]]\nhost = "a.org"\ntopic = ["water"]\n', 'unknown key "topic"'),  # a typo is not silently ignored
        ('[[preset]]\ntopics = ["water"]\n', '"host" is missing'),
        ('[[preset]]\nhost = "https://a.org/path"\n', "only the host name"),
        ('[[preset]]\nhost = "a.org"\ntopics = "water"\n', '"topics" must be a list'),
        ('[[preset]]\nhost = "a.org"\n[[preset]]\nhost = "A.org"\n', "already set"),
        ("[[preset]\nhost =", "not valid TOML"),
    ],
)
def test_a_bad_presets_file_says_which_entry_and_what_is_wrong(tmp_path: Path, text: str, must_say: str) -> None:
    with pytest.raises(PresetError) as refused:
        load_presets(write(tmp_path, text))
    assert must_say in str(refused.value)
    assert "picker_presets.toml" in str(refused.value)


def test_the_error_names_the_entry_number(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        '[[preset]]\nhost = "ok.org"\ntopics = ["water"]\n\n[[preset]]\nhost = "bad.org"\ntopics = ["nope"]\n',
    )
    with pytest.raises(PresetError) as refused:
        load_presets(path)
    assert "entry 2" in str(refused.value) and "bad.org" in str(refused.value) and "nope" in str(refused.value)


# --- tags taken away after approval -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("new", "old_license", "stays"),
    [
        (PageTags(["water"], "cc-by"), "public-domain", True),  # one known license to another
        (PageTags(["fire"], "public-domain"), "public-domain", True),  # topics edited, one kept
        (PageTags([], "cc-by"), "cc-by", False),  # no topic left
        (PageTags(["water"], None), "cc-by", False),  # license removed
        (PageTags(["water"], "unknown"), "public-domain", False),  # a new unknown license needs a new confirm
        (PageTags(["fire"], "unknown"), "unknown", True),  # unknown that was already confirmed
        (PageTags([], "unknown"), "unknown", False),  # but still not without a topic
    ],
)
def test_keeps_approval(new: PageTags, old_license: str | None, stays: bool) -> None:
    assert tags.keeps_approval(new, old_license) is stays
