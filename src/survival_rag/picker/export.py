"""Export: write the approved sections of the staging database to the corpus folder.

  staging (approved sections)  ->  export_corpus()  ->  <corpus>/<host>/<slug>-<id8>.md
                                                       <corpus>/index.jsonl
                                                       <corpus>/.picker-manifest.json

This is the only file that knows where the corpus folder is, and the only one that writes to it.
Crawling and staging never do. Scraped text is untrusted, so here it is only ever written out as bytes:
nothing is executed and nothing goes to a model or a tool.

Three promises keep the corpus folder safe to share with other things:

- Stable names. A file's name comes from its URL (and a section's position), never from its text, so
  a re-crawl with new text rewrites the same file instead of leaving a stale one behind.
- A manifest of what the picker wrote, with the sha256 of each file's bytes. Export only ever deletes
  or overwrites a file that is in the manifest and still has the bytes the picker wrote. A file you add
  or edit by hand is left alone, and the report says so.
- Every path is checked to be inside the corpus folder before the first byte is written.
"""

import hashlib
import json
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlsplit, urlunsplit

from survival_rag import config
from survival_rag.picker.staging import ExportablePage, Staging, content_hash
from survival_rag.picker.tags import ApprovalRefused, PageTags, TagError, check_approval, validate_tags

ExportMode = Literal["page", "section"]

MANIFEST_NAME = ".picker-manifest.json"
INDEX_NAME = "index.jsonl"

# Cap each part of a path so the whole stays well under Windows' 260 character limit even with a long
# corpus folder in front: about 40 + 60 + 1 + 80 + 9 + 4 + 40 + 3 = 237 characters in section mode.
_HOST_CHARS = 60
_SLUG_CHARS = 80
_HEADING_CHARS = 40
_ID_CHARS = 8

# Names Windows will not let a folder or file have. A file name always ends in "-<id8>.md", so only the
# host folder can be one of these (a host called "con"); it gets a suffix.
_WINDOWS_RESERVED = frozenset({"con", "prn", "aux", "nul", *(f"com{n}" for n in range(1, 10)), *(f"lpt{n}" for n in range(1, 10))})

# Characters that are legal in a JSON string but that YAML reads as a line break or refuses raw. JSON
# does not escape them, so they are escaped by hand: a title must never be able to end its own line.
_YAML_UNSAFE = re.compile("[\x7f-\x9f  ﻿￾￿]")
_NOT_SAFE = re.compile(r"[^a-z0-9]+")


class ExportError(Exception):
    """Export cannot continue. Nothing has been written when this is raised."""


class UnsafePath(ExportError):
    """A path that would land outside the corpus folder."""


@dataclass(frozen=True)
class ExportItem:
    """One line of the report. `path` is relative to the corpus folder with forward slashes. For a page
    that is skipped before any file is planned it is the page's address instead."""

    path: str
    reason: str


@dataclass
class ExportReport:
    corpus_dir: str
    per: ExportMode
    dry_run: bool
    written: list[ExportItem] = field(default_factory=list)
    unchanged: list[ExportItem] = field(default_factory=list)
    removed: list[ExportItem] = field(default_factory=list)
    kept: list[ExportItem] = field(default_factory=list)  # in the manifest, but edited by hand: left alone
    skipped: list[ExportItem] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        def rows(items: list[ExportItem]) -> list[dict[str, str]]:
            return [{"path": i.path, "reason": i.reason} for i in items]

        return {
            "corpus_dir": self.corpus_dir,
            "per": self.per,
            "dry_run": self.dry_run,
            "written": rows(self.written),
            "unchanged": rows(self.unchanged),
            "removed": rows(self.removed),
            "kept": rows(self.kept),
            "skipped": rows(self.skipped),
        }


def default_corpus_dir() -> Path:
    """The configured corpus folder. Read when called, so the setting can be changed after import."""
    return config.PICKER_CORPUS_DIR


# --- names ------------------------------------------------------------------------------------------


def _slug(text: str, limit: int) -> str:
    """Lowercase a to z, 0 to 9 and single hyphens only, cut at `limit`. Accents fold to their letter
    and anything else (other scripts, symbols, dots, slashes, colons) becomes a hyphen or is dropped."""
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    return _NOT_SAFE.sub("-", folded).strip("-")[:limit].strip("-")


def normalize_url(url: str) -> str:
    """The address with the parts that do not change the page removed: letter case in the scheme and
    host, a default port, an empty path and the #fragment. The file name hashes this."""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    default_port = {"http": 80, "https": 443}.get(scheme)
    netloc = host if port in (None, default_port) else f"{host}:{port}"
    return urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))


def _host_folder(url: str) -> str:
    folder = _slug(urlsplit(url).hostname or "", _HOST_CHARS) or "site"
    return f"{folder}-host" if folder in _WINDOWS_RESERVED else folder


def _file_stem(url: str) -> str:
    """`<slug>-<id8>`: the slug is for people, the hash is what makes two URLs never share a name."""
    slug = _slug(unquote(urlsplit(url).path), _SLUG_CHARS) or "index"
    id8 = hashlib.sha256(normalize_url(url).encode("utf-8")).hexdigest()[:_ID_CHARS]
    return f"{slug}-{id8}"


def _inside(root: Path, relative: str) -> Path:
    """The full path for `relative`, or UnsafePath if it would not be inside `root`.

    The names are built from safe characters already; this is the check that does not trust that.
    resolve() collapses ".." and follows links, so a symlink inside the corpus folder cannot lead out
    either. An absolute path or a drive letter in `relative` replaces the root and fails the same test.
    """
    path = (root / relative).resolve()
    if path == root or not path.is_relative_to(root):
        raise UnsafePath(f"{relative!r} would be outside the corpus folder")
    return path


# --- file contents ----------------------------------------------------------------------------------


def _yaml_value(value: object) -> str:
    """One front matter value. JSON is valid YAML, so quotes, colons, newlines and "---" in a title are
    escaped by the JSON rules and cannot end the front matter early."""
    encoded = json.dumps(value, ensure_ascii=False)
    return _YAML_UNSAFE.sub(lambda m: f"\\u{ord(m.group()):04x}", encoded)


def _front_matter(fields: dict[str, object]) -> str:
    lines = "\n".join(f"{key}: {_yaml_value(value)}" for key, value in fields.items())
    return f"---\n{lines}\n---\n"


@dataclass(frozen=True)
class _Planned:
    data: bytes
    record: dict[str, object] | None  # the index line (without its path); None for the index itself


def _fields(page: ExportablePage, body: str, section_title: str | None) -> dict[str, object]:
    fetched = page.fetched_at[:10]  # fetched_at is an ISO timestamp; the date is its first ten characters
    return {
        "source_url": page.url,
        "title": page.title,
        "date_fetched": fetched,
        "license": page.license,
        "topic": page.topics,
        "safety_tags": page.safety_tags,
        "content_hash": content_hash(body),
        "section_title": section_title,
    }


def _file(fields: dict[str, object], body: str) -> _Planned:
    # Bytes, not text mode: Windows would turn "\n" into "\r\n" and the next run would see a change.
    return _Planned((_front_matter(fields) + "\n" + body.strip("\n") + "\n").encode("utf-8"), dict(fields))


def _refusal(page: ExportablePage) -> str | None:
    """Why the approval rule would not allow this page now, or None. Staging enforces the rule when
    it approves; this is the second look, in case the database was changed some other way. The license
    "unknown" is allowed here: approving it already took a confirm."""
    try:
        validate_tags(page.topics, page.license, page.safety_tags)
        check_approval({page.id: PageTags(page.topics, page.license, page.safety_tags)}, confirm_unknown_license=True)
    except TagError as error:
        return f"tags are not in the vocabulary: {error}"
    except ApprovalRefused:
        return "needs at least one topic and a license before it can be exported"
    return None


def _plan(pages: list[ExportablePage], root: Path, per: ExportMode, report: ExportReport) -> dict[str, _Planned]:
    """Every file this export wants, by relative path. Pages that fail are reported and left out."""
    planned: dict[str, _Planned] = {}

    def add(relative: str, item: _Planned, url: str) -> None:
        _inside(root, relative)  # raises before anything is written
        if relative in planned:  # two addresses with the same slug and the same 8 hash characters
            report.skipped.append(ExportItem(url, f"its file name {relative} is already used by another page"))
            return
        planned[relative] = item

    for page in pages:
        refusal = _refusal(page)
        if refusal is not None:
            report.skipped.append(ExportItem(page.url, refusal))
            continue
        folder, stem = _host_folder(page.url), _file_stem(page.url)
        if per == "page":
            body = "\n\n".join(section.markdown.strip("\n") for section in page.sections)
            add(f"{folder}/{stem}.md", _file(_fields(page, body, None), body), page.url)
            continue
        for section in page.sections:
            heading = _slug(section.heading or "", _HEADING_CHARS) or ("intro" if section.heading is None else "section")
            name = f"{folder}/{stem}--{section.position}-{heading}.md"
            add(name, _file(_fields(page, section.markdown, section.heading), section.markdown), page.url)
    return planned


def _index(planned: dict[str, _Planned]) -> _Planned | None:
    """One JSON line per exported file, sorted by path. ensure_ascii keeps the line ending only at the
    end of the line: raw U+2028 inside a title would split it for readers that split on it."""
    lines = [
        json.dumps({**item.record, "path": relative}, ensure_ascii=True)
        for relative, item in sorted(planned.items())
        if item.record is not None
    ]
    return _Planned(("\n".join(lines) + "\n").encode("utf-8"), None) if lines else None


# --- the manifest and the files ---------------------------------------------------------------------


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_manifest(root: Path) -> dict[str, str]:
    path = root / MANIFEST_NAME
    if not path.is_file():
        return {}
    try:
        files = json.loads(path.read_text(encoding="utf-8"))["files"]
        if not (isinstance(files, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in files.items())):
            raise TypeError("files is not a map of names to hashes")
    except (OSError, ValueError, KeyError, TypeError) as error:
        # Guessing would risk deleting the wrong thing, so stop and let the person look.
        raise ExportError(f"{MANIFEST_NAME} cannot be read ({error}). Fix or delete it, then export again.") from error
    return files


def _write_atomic(path: Path, data: bytes) -> None:
    """Write beside the target and swap it in, so a crash leaves the old file or the new one, never half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".picker-", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as temp:
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp_name, path)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def _remove(path: Path, root: Path) -> None:
    path.unlink()
    # Drop the host folder if that was its last file, but only empty folders and never the corpus folder.
    parent = path.parent
    while parent != root:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def export_corpus(
    staging: Staging,
    corpus_dir: Path,
    *,
    per: ExportMode = "page",
    write_index: bool = True,
    dry_run: bool = False,
) -> ExportReport:
    """Make the corpus folder match what is approved now. Safe to run again: a second run writes nothing.

    `per="page"` writes one file per page holding its approved sections in order. `per="section"` writes
    one file per approved section. With `dry_run` the report says what would happen and nothing is
    written, removed or created.
    """
    report = ExportReport(str(corpus_dir), per, dry_run)
    root = corpus_dir.resolve()
    planned = _plan(staging.approved_for_export(), root, per, report)
    index = _index(planned) if write_index else None
    if index is not None:
        planned[INDEX_NAME] = index
    manifest = _read_manifest(root)
    for relative in manifest:
        _inside(root, relative)  # a hand-edited manifest must not be able to point a delete outside

    kept_hashes: dict[str, str] = {}  # the new manifest: what the picker owns after this run
    # The index goes last in the report, after the files it lists.
    for relative, item in sorted(planned.items(), key=lambda entry: (entry[0] == INDEX_NAME, entry[0])):
        path = _inside(root, relative)
        new_bytes = item.data
        if not path.exists():
            report.written.append(ExportItem(relative, "new file"))
        elif not path.is_file():
            report.skipped.append(ExportItem(relative, "a folder is in the way"))
            continue
        else:
            current = path.read_bytes()
            if current == new_bytes:
                report.unchanged.append(ExportItem(relative, "same bytes"))
                kept_hashes[relative] = _sha(new_bytes)
                continue
            if relative not in manifest:
                report.skipped.append(ExportItem(relative, "a file the picker did not write is already there"))
                continue
            if _sha(current) != manifest[relative]:
                report.kept.append(ExportItem(relative, "edited by hand since the picker wrote it, so it was left alone"))
                kept_hashes[relative] = manifest[relative]
                continue
            report.written.append(ExportItem(relative, "text changed"))
        kept_hashes[relative] = _sha(new_bytes)
        if not dry_run:
            _write_atomic(path, new_bytes)

    for relative, wrote in sorted(manifest.items()):
        if relative in planned:
            continue
        path = _inside(root, relative)
        if not path.is_file():
            continue  # already gone: nothing to remove and nothing to remember
        if _sha(path.read_bytes()) != wrote:
            report.kept.append(ExportItem(relative, "no longer exported, but edited by hand, so it was left alone"))
            kept_hashes[relative] = wrote
            continue
        report.removed.append(ExportItem(relative, "no longer approved, or the export mode changed"))
        if not dry_run:
            _remove(path, root)

    if not dry_run and kept_hashes != manifest:
        manifest_path = root / MANIFEST_NAME
        if kept_hashes:
            text = json.dumps({"version": 1, "files": kept_hashes}, indent=2, sort_keys=True)
            _write_atomic(manifest_path, (text + "\n").encode("utf-8"))
        else:
            manifest_path.unlink(missing_ok=True)
    return report
