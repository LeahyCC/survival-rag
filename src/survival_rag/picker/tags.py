"""Tags for the Corpus Picker: the vocabulary, the site presets and the rule for who may be approved.

  vocabulary (here)  ->  GET /picker/api/vocab  ->  the page's tag controls
  picker_presets.toml (read here)  ->  Staging fills a new page's tags from its host
  approval rule (here)  ->  Staging refuses to approve a page the rule does not allow

Domain rules live in this file and nowhere else: staging.py only stores, server.py only wires HTTP and
the React page only displays what /vocab says. Adding a topic or a license is a change to the tuples
below and nothing more.

Tags describe the source, not its text, so they sit on the page and its sections use them.
"""

import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from survival_rag import config


@dataclass(frozen=True)
class Choice:
    """One allowed value: the id that is stored, a plain label, and a line that says what it means."""

    id: str
    label: str
    description: str = ""


TOPICS: tuple[Choice, ...] = (
    Choice("water", "Water"),
    Choice("first-aid", "First aid"),
    Choice("food", "Food"),
    Choice("shelter", "Shelter"),
    Choice("fire", "Fire"),
    Choice("navigation", "Navigation"),
    Choice("weather", "Weather"),
    Choice("radio", "Radio"),
    Choice("power", "Power"),
    Choice("tools", "Tools"),
    Choice("sanitation", "Sanitation"),
    Choice("security", "Security"),
    Choice("disaster-prep", "Disaster prep"),
    Choice("other", "Other"),
)

# Exactly one per page. NULL in the database means "not chosen yet", which is not the same as "unknown":
# unknown is a decision (we looked and could not tell), and it needs a loud confirm to approve.
LICENSES: tuple[Choice, ...] = (
    Choice("public-domain", "Public domain", "No copyright. Safe to keep and reuse."),
    Choice("cc-by", "CC BY", "Creative Commons, credit the author."),
    Choice("cc-by-sa", "CC BY-SA", "Creative Commons, credit the author and share alike."),
    Choice("non-commercial", "Non-commercial", "Free for personal use only."),
    Choice("unknown", "Unknown", "We could not tell. We may not be allowed to keep this text."),
)

SAFETY_TAGS: tuple[Choice, ...] = (
    Choice(
        "medical-verify",
        "Medical, verify",
        "Health advice. Check it against a trusted medical source before acting on it.",
    ),
    Choice(
        "never-eat",
        "Never eat on RAG advice",
        "Mushrooms and wild plants. A wrong guess can kill, so answers must never say to eat something.",
    ),
    Choice("historical", "Historical, pre-1930 source", "Old text. Methods, doses and limits may be out of date."),
    Choice("community-advice", "Community advice", "Written by hobbyists, not an official body. Treat it as opinion."),
)

TOPIC_IDS = tuple(choice.id for choice in TOPICS)
LICENSE_IDS = tuple(choice.id for choice in LICENSES)
SAFETY_TAG_IDS = tuple(choice.id for choice in SAFETY_TAGS)

UNKNOWN_LICENSE = "unknown"


def vocabulary() -> dict[str, list[dict[str, str]]]:
    """The three lists as plain data, in the order the page should show them."""

    def rows(choices: Sequence[Choice]) -> list[dict[str, str]]:
        return [{"id": c.id, "label": c.label, "description": c.description} for c in choices]

    return {"topics": rows(TOPICS), "licenses": rows(LICENSES), "safety_tags": rows(SAFETY_TAGS)}


class TagError(ValueError):
    """A tag value that is not in the vocabulary. The message says which one and what is allowed."""


def _check_each(kind: str, values: Iterable[str], allowed: Sequence[str]) -> list[str]:
    """The values in vocabulary order with repeats dropped, or TagError for the first stranger."""
    chosen = set(values)
    for value in chosen:
        if value not in allowed:
            raise TagError(f'{kind} "{value}" is not allowed. Choose from: {", ".join(allowed)}')
    return [value for value in allowed if value in chosen]  # one fixed order, so equal tags compare equal


def validate_tags(
    topics: Iterable[str], license: str | None, safety_tags: Iterable[str]
) -> tuple[list[str], str | None, list[str]]:
    """Check every value against the vocabulary and return them in a fixed order.

    A license of None is allowed here: it means "not chosen yet", and the approval rule is what
    insists on one. Saving a half-filled form is fine; approving from it is not.
    """
    if license is not None and license not in LICENSE_IDS:
        raise TagError(f'license "{license}" is not allowed. Choose from: {", ".join(LICENSE_IDS)}')
    return _check_each("topic", topics, TOPIC_IDS), license, _check_each("safety tag", safety_tags, SAFETY_TAG_IDS)


# --- the approval rule ------------------------------------------------------------------------------


@dataclass(frozen=True)
class PageTags:
    """The tags on one page, as stored. `from_preset` is True until a person saves them."""

    topics: list[str] = field(default_factory=list)
    license: str | None = None
    safety_tags: list[str] = field(default_factory=list)
    from_preset: bool = False

    @property
    def complete(self) -> bool:
        return bool(self.topics) and self.license is not None


class ApprovalRefused(Exception):
    """Approval is not allowed for these pages. Nothing has been changed when this is raised."""

    def __init__(self, untagged_page_ids: list[int], unknown_license_page_ids: list[int]) -> None:
        self.untagged_page_ids = untagged_page_ids
        self.unknown_license_page_ids = unknown_license_page_ids
        if untagged_page_ids:
            named = ", ".join(f"#{i}" for i in untagged_page_ids)
            message = f"These pages need at least one topic and a license before they can be approved: {named}."
        else:
            named = ", ".join(f"#{i}" for i in unknown_license_page_ids)
            message = (
                f"These pages have license unknown, so we may not be allowed to keep their text: {named}. "
                "Check the site's terms, then confirm to approve them anyway."
            )
        super().__init__(message)

    @property
    def reason(self) -> str:
        return "untagged" if self.untagged_page_ids else "unknown_license"


def check_approval(tags_by_page: Mapping[int, PageTags], *, confirm_unknown_license: bool = False) -> None:
    """Raise ApprovalRefused unless every page may be approved. All or nothing: one bad page refuses all.

    Untagged is checked first and cannot be confirmed away. An unknown license can be, but only on
    purpose: the caller must say so, so a plain bulk "approve" never keeps text we may not be allowed to.
    """
    untagged = [page_id for page_id, tags in tags_by_page.items() if not tags.complete]
    unknown = [page_id for page_id, tags in tags_by_page.items() if tags.license == UNKNOWN_LICENSE and tags.complete]
    if untagged or (unknown and not confirm_unknown_license):
        raise ApprovalRefused(sorted(untagged), [] if untagged else sorted(unknown))


def keeps_approval(new_tags: PageTags, old_license: str | None) -> bool:
    """Whether an approved page may stay approved after its tags change to `new_tags`.

    This is the other half of the gate: check_approval stops a page being approved without tags, and
    this stops tags being taken away afterwards. The same rule decides, without a confirm, with one
    allowance: a license that was already unknown was confirmed when the page was approved, so saving
    it again (say, to edit a topic) is not a new decision. Changing a license *to* unknown is.
    """
    try:
        check_approval({0: new_tags}, confirm_unknown_license=old_license == UNKNOWN_LICENSE)
    except ApprovalRefused:
        return False
    return True


# --- site presets -----------------------------------------------------------------------------------


class PresetError(ValueError):
    """The presets file cannot be used. The message names the file and the entry."""


@dataclass(frozen=True)
class Preset:
    host: str
    topics: list[str]
    license: str | None
    safety_tags: list[str]


_PRESET_KEYS = frozenset({"host", "topics", "license", "safety_tags", "note"})


def load_presets(path: Path | None = None) -> dict[str, Preset]:
    """Presets by host, checked against the vocabulary. A missing file means no presets.

    A wrong entry stops the picker at start with a message that names it, instead of tagging pages with
    a value the page cannot show.
    """
    path = path or config.PICKER_PRESETS_FILE
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    try:
        data = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as error:
        raise PresetError(f"{path.name} is not valid TOML: {error}") from error
    entries = data.get("preset", [])
    if not isinstance(entries, list):
        raise PresetError(f'{path.name}: "preset" must be a list of [[preset]] entries')
    presets: dict[str, Preset] = {}
    for number, entry in enumerate(entries, start=1):
        preset = _read_entry(path.name, number, entry)
        if preset.host in presets:
            raise PresetError(f'{path.name}, entry {number} (host "{preset.host}"): this host is already set above')
        presets[preset.host] = preset
    return presets


def _read_entry(file: str, number: int, entry: object) -> Preset:
    where = f"{file}, entry {number}"
    if not isinstance(entry, dict):
        raise PresetError(f"{where}: expected a [[preset]] table")
    host = entry.get("host")
    if not isinstance(host, str) or not host.strip():
        raise PresetError(f'{where}: "host" is missing. Give the exact host, for example "www.ready.gov"')
    where = f'{where} (host "{host}")'
    if "/" in host or ":" in host or host != host.strip():
        raise PresetError(f'{where}: "host" must be only the host name, with no scheme, port or path')
    unknown_keys = sorted(set(entry) - _PRESET_KEYS)
    if unknown_keys:
        raise PresetError(f'{where}: unknown key "{unknown_keys[0]}". Allowed: {", ".join(sorted(_PRESET_KEYS))}')
    topics, safety = entry.get("topics", []), entry.get("safety_tags", [])
    license = entry.get("license")
    for key, value in (("topics", topics), ("safety_tags", safety)):
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise PresetError(f'{where}: "{key}" must be a list of words')
    if license is not None and not isinstance(license, str):
        raise PresetError(f'{where}: "license" must be one word')
    try:
        checked_topics, checked_license, checked_safety = validate_tags(topics, license, safety)
    except TagError as error:
        raise PresetError(f"{where}: {error}") from error
    return Preset(host.lower(), checked_topics, checked_license, checked_safety)
