"""Staging: the SQLite database between the crawler and the corpus folder.

  crawl -> stage() -> pages + sections in picker.db -> (later) UI approves -> (later) export

Every fetched page is cleaned once, stored with its raw HTML and its sections, and checked against
what is already staged for exact and near duplicates. Staging is also the fetcher's page cache, so a
page that is already staged is never requested again, even in a later run.

Pages are untrusted data. Everything here stores text and reads it back as text: nothing is
executed, nothing goes to a model or a tool, and every query is parameterized.
"""

import hashlib
import json
import re
import sqlite3
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from survival_rag import config
from survival_rag.picker.clean import clean_page
from survival_rag.picker.fetch import Blocked, CrawlEvent, FetchedPage, Fetcher, PageCache, Skipped
from survival_rag.picker.tags import PageTags, Preset, check_approval, keeps_approval, load_presets, validate_tags

Status = Literal["staged", "approved", "rejected"]
JobStatus = Literal["running", "done", "blocked", "failed"]
EventKind = Literal["fetched", "skipped", "blocked"]

# The database file inside config.PICKER_STAGING_DIR.
DB_NAME = "picker.db"

# Text on the job_events row of a page that came from staging instead of the network.
ALREADY_STAGED = "already staged, not requested"

# Each entry takes the database from version N to N + 1, and PRAGMA user_version records N + 1. Never
# edit an entry that has shipped: add a new one at the end (entry 2 adds the tag columns this way), so a
# database made by an older version upgrades in place and keeps its data.
MIGRATIONS: list[str] = [
    """
    CREATE TABLE jobs (
        id INTEGER PRIMARY KEY,
        start_url TEXT NOT NULL,
        max_pages INTEGER NOT NULL,
        max_depth INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done', 'blocked', 'failed')),
        message TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        finished_at TEXT
    );

    CREATE TABLE job_events (
        id INTEGER PRIMARY KEY,
        job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
        url TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('fetched', 'skipped', 'blocked')),
        reason TEXT NOT NULL DEFAULT '',
        at TEXT NOT NULL
    );
    CREATE INDEX job_events_by_job ON job_events (job_id, id);

    CREATE TABLE pages (
        id INTEGER PRIMARY KEY,
        url TEXT NOT NULL UNIQUE,
        final_url TEXT NOT NULL,
        title TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        http_status INTEGER NOT NULL,
        content_type TEXT NOT NULL,
        headers TEXT NOT NULL,
        raw_html TEXT NOT NULL,
        markdown TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'staged' CHECK (status IN ('staged', 'approved', 'rejected')),
        job_id INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
        duplicate_of INTEGER REFERENCES pages(id) ON DELETE SET NULL,
        near_duplicate_of INTEGER REFERENCES pages(id) ON DELETE SET NULL,
        near_duplicate_score REAL
    );
    CREATE INDEX pages_by_hash ON pages (content_hash);
    CREATE INDEX pages_by_status ON pages (status);
    CREATE INDEX pages_by_job ON pages (job_id);

    CREATE TABLE sections (
        id INTEGER PRIMARY KEY,
        page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        heading TEXT,
        level INTEGER NOT NULL,
        markdown TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'staged' CHECK (status IN ('staged', 'approved', 'rejected')),
        duplicate_of INTEGER REFERENCES sections(id) ON DELETE SET NULL
    );
    CREATE INDEX sections_by_page ON sections (page_id, position);
    CREATE INDEX sections_by_hash ON sections (content_hash);
    """,
    # 2: tags. They sit on the page and its sections use them. The lists are JSON text, kept as a JSON
    # array by the CHECKs. The words themselves are not listed here: the vocabulary is in tags.py and
    # grows over time, while a shipped migration cannot change, so staging validates every write against
    # tags.py instead. license is NULL until chosen. tags_from_preset is 1 while the tags are a site
    # preset's guess that nobody has saved yet.
    """
    ALTER TABLE pages ADD COLUMN topics TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(topics) AND json_type(topics) = 'array');
    ALTER TABLE pages ADD COLUMN license TEXT;
    ALTER TABLE pages ADD COLUMN safety_tags TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(safety_tags) AND json_type(safety_tags) = 'array');
    ALTER TABLE pages ADD COLUMN tags_from_preset INTEGER NOT NULL DEFAULT 0 CHECK (tags_from_preset IN (0, 1));
    CREATE INDEX pages_by_license ON pages (license);
    """,
]

# How long one connection waits for another's write lock before giving up. A crawl thread and the
# web server both write, and a short wait is normal, not an error.
_BUSY_TIMEOUT_MS = 5000
_SHINGLE_WORDS = 5
_WORD = re.compile(r"\w+")


# --- small pure helpers -----------------------------------------------------------------------------


def content_hash(markdown: str) -> str:
    """sha256 of the text with its formatting noise removed, for pages and sections alike.

    Two copies of a page differ in spacing all the time (a line wrapped differently, a non-breaking
    space, full-width characters) while saying the same thing. NFKC folds the look-alike characters
    together and collapsing whitespace folds the spacing, so those copies hash the same. A real
    change to the words always changes the hash.
    """
    normalized = " ".join(unicodedata.normalize("NFKC", markdown).split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def word_shingles(text: str, size: int = _SHINGLE_WORDS) -> set[str]:
    """Every run of `size` consecutive words, lowercased. A text shorter than that is one shingle."""
    words = _WORD.findall(unicodedata.normalize("NFKC", text).lower())
    if not words:
        return set()
    if len(words) <= size:
        return {" ".join(words)}
    return {" ".join(words[i : i + size]) for i in range(len(words) - size + 1)}


def jaccard(a: set[str], b: set[str]) -> float:
    """Shared items over all items: 1.0 for identical sets, 0.0 for nothing in common."""
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


# --- what the queries return ------------------------------------------------------------------------


@dataclass(frozen=True)
class PageSummary:
    id: int
    url: str
    title: str
    status: Status
    fetched_at: str
    job_id: int | None
    duplicate_of: int | None
    near_duplicate_of: int | None
    near_duplicate_score: float | None
    topics: list[str]
    license: str | None
    safety_tags: list[str]
    tags_from_preset: bool


@dataclass(frozen=True)
class StagedSection:
    id: int
    page_id: int
    position: int
    heading: str | None
    level: int
    markdown: str
    content_hash: str
    status: Status
    duplicate_of: int | None


@dataclass(frozen=True)
class PageDetail(PageSummary):
    final_url: str
    http_status: int
    content_type: str
    headers: dict[str, str]
    markdown: str
    content_hash: str
    sections: list[StagedSection]


@dataclass(frozen=True)
class ExportablePage:
    """What export needs from one page: its source, its tags as stored, and its approved sections."""

    id: int
    url: str
    title: str
    fetched_at: str
    topics: list[str]
    license: str | None
    safety_tags: list[str]
    sections: list[StagedSection]  # approved only, in page order


@dataclass(frozen=True)
class JobEvent:
    id: int
    job_id: int
    url: str
    kind: EventKind
    reason: str
    at: str


@dataclass(frozen=True)
class Job:
    id: int
    start_url: str
    max_pages: int
    max_depth: int
    status: JobStatus
    message: str
    created_at: str
    finished_at: str | None
    events: list[JobEvent] = field(default_factory=list)


_SUMMARY_COLUMNS = (
    "id, url, title, status, fetched_at, job_id, duplicate_of, near_duplicate_of, near_duplicate_score,"
    " topics, license, safety_tags, tags_from_preset"
)


def _summary_fields(row: sqlite3.Row) -> dict[str, object]:
    """A row of _SUMMARY_COLUMNS as PageSummary fields: the JSON lists decoded, the 0/1 flag a bool."""
    fields = dict(row)
    fields["topics"] = json.loads(fields["topics"])
    fields["safety_tags"] = json.loads(fields["safety_tags"])
    fields["tags_from_preset"] = bool(fields["tags_from_preset"])
    return fields


class Staging:
    """The picker database. Safe to use from several threads at once.

    A connection is opened for each call instead of being kept. Feature 4 runs a crawl in a background
    thread while web requests read the same file. A sqlite3 connection must not be shared across
    threads (Python refuses by default), and even where it is allowed, two threads on one connection
    interleave their transactions. A connection per call is cheap for a local file, and WAL mode lets
    readers carry on while the crawl thread writes.

    It implements the fetcher's PageCache: `get` rebuilds a FetchedPage from the stored row and `put`
    stages the page.
    """

    def __init__(
        self,
        path: Path,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        presets: Mapping[str, Preset] | None = None,
    ) -> None:
        self.path = path
        self._now = now
        # Read once, here, so a mistake in the presets file stops the picker at start with a message
        # that names the entry, not in the middle of a crawl.
        self._presets = load_presets() if presets is None else presets
        path.parent.mkdir(parents=True, exist_ok=True)
        self._migrate()

    # --- connections ------------------------------------------------------------------------------

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        # isolation_level=None: no hidden transactions. _write() opens its own, so what is atomic is
        # written down where it happens.
        conn = sqlite3.connect(self.path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
            # SQLite ignores foreign keys unless every connection asks for them.
            conn.execute("PRAGMA foreign_keys = ON")
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """One all-or-nothing write. IMMEDIATE takes the write lock up front, so two writers queue
        (up to the busy timeout) instead of failing halfway through a read-then-write."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def _migrate(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")  # stays on in the file once set
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
                # The version bump is in the same script as the change, so a failed migration leaves
                # the old version and the old schema, never half of each.
                body = script.strip().rstrip(";")  # so a migration may leave off its last semicolon
                try:
                    conn.executescript(f"BEGIN IMMEDIATE;\n{body};\nPRAGMA user_version = {int(number)};\nCOMMIT;")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise

    # --- the fetcher's cache ----------------------------------------------------------------------

    def get(self, url: str) -> FetchedPage | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT url, final_url, http_status, content_type, headers, raw_html, fetched_at FROM pages WHERE url = ?",
                (url,),
            ).fetchone()
        if row is None:
            return None
        html = row["raw_html"]
        return FetchedPage(
            url=row["url"],
            final_url=row["final_url"],
            status=row["http_status"],
            content_type=row["content_type"],
            headers=json.loads(row["headers"]),
            html=html,
            size=len(html.encode("utf-8")),  # the wire size is not stored; the text's size is close
            fetched_at=datetime.fromisoformat(row["fetched_at"]),
        )

    def put(self, url: str, response: FetchedPage) -> None:
        self.stage(response)

    # --- staging a page ---------------------------------------------------------------------------

    def stage(self, page: FetchedPage, *, job_id: int | None = None) -> int:
        """Clean and store one page, then flag duplicates. Returns the page id.

        A page seen again with the same cleaned text changes nothing, so an approval survives a new
        crawl. If the text changed, the row and its sections are replaced and the status goes back to
        staged: what was approved is no longer what is stored. Its tags stay: they describe the source,
        not the text, so changed text is still from the same site under the same license.

        A page from a host with a preset starts with the preset's tags. Only a new page does: the
        update below never touches the tag columns, so a preset cannot overwrite what a person chose.
        """
        # Cleaning is slow and pure, so it runs before the write lock is taken: a crawl thread must not
        # hold up the UI's approve and reject clicks while it parses HTML. The cheap look at the stored
        # row first lets an unchanged page skip even that.
        with self._connect() as conn:
            seen = conn.execute("SELECT id, raw_html FROM pages WHERE url = ?", (page.url,)).fetchone()
        if seen is not None and seen["raw_html"] == page.html:
            return int(seen["id"])  # same bytes give the same markdown
        cleaned = clean_page(page.html, page.final_url)
        page_hash = content_hash(cleaned.markdown)
        section_hashes = [content_hash(section.markdown) for section in cleaned.sections]
        with self._write() as conn:
            # Read again under the lock: another thread may have staged this URL since the look above.
            existing = conn.execute("SELECT id, content_hash FROM pages WHERE url = ?", (page.url,)).fetchone()
            if existing is not None and existing["content_hash"] == page_hash:
                return int(existing["id"])
            stored = (
                page.final_url, cleaned.title, page.fetched_at.isoformat(), page.status, page.content_type,
                json.dumps(page.headers), page.html, cleaned.markdown, page_hash,
            )  # fmt: skip
            old_section_hashes: list[str] = []
            if existing is None:
                cursor = conn.execute(
                    "INSERT INTO pages (final_url, title, fetched_at, http_status, content_type, headers, raw_html,"
                    " markdown, content_hash, job_id, url, topics, license, safety_tags, tags_from_preset)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*stored, job_id, page.url, *self._preset_columns(page.url)),
                )
                page_id = int(cursor.lastrowid or 0)
            else:
                page_id = int(existing["id"])
                old_section_hashes = [
                    r[0] for r in conn.execute("SELECT content_hash FROM sections WHERE page_id = ?", (page_id,))
                ]
                conn.execute("DELETE FROM sections WHERE page_id = ?", (page_id,))
                conn.execute(
                    "UPDATE pages SET final_url = ?, title = ?, fetched_at = ?, http_status = ?, content_type = ?,"
                    " headers = ?, raw_html = ?, markdown = ?, content_hash = ?, status = 'staged',"
                    " job_id = COALESCE(?, job_id) WHERE id = ?",
                    (*stored, job_id, page_id),
                )
            conn.executemany(
                "INSERT INTO sections (page_id, position, heading, level, markdown, content_hash) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (page_id, s.position, s.heading, s.level, s.markdown, h)
                    for s, h in zip(cleaned.sections, section_hashes, strict=True)
                ],
            )
            # Pages that pointed at the old text must be re-pointed, so reflag the old hash as well.
            page_hashes = {page_hash}
            if existing is not None:
                page_hashes.add(existing["content_hash"])
            # Near flags are checked again for this page, for pages that pointed near it, and for any
            # page whose exact flag just changed: a copy that stops being exact (its original was
            # edited) may now be a near copy, and its old near flag was cleared when it was exact.
            recheck = {page_id: None, **dict.fromkeys(_near_dependents(conn, page_id))}
            for hash_ in page_hashes:
                recheck.update(dict.fromkeys(_flag_exact_pages(conn, hash_)))
            for hash_ in {*section_hashes, *old_section_hashes}:
                _flag_exact_sections(conn, hash_)
            for target in recheck:
                _flag_near(conn, target)
            return page_id

    # --- approving --------------------------------------------------------------------------------

    def set_page_status(
        self, page_ids: Sequence[int], status: Status, *, confirm_unknown_license: bool = False
    ) -> None:
        """Set the pages and every section they hold. A bad status is refused by the CHECK constraint.

        Approving also needs tags (see tags.check_approval). The check and the write are one
        transaction, so a refusal changes nothing and a bulk approve is all or nothing. Rejecting and
        going back to staged never need tags.
        """
        with self._write() as conn:
            if status == "approved":
                _require_approvable(conn, page_ids, confirm_unknown_license)
            conn.executemany("UPDATE pages SET status = ? WHERE id = ?", [(status, i) for i in page_ids])
            conn.executemany("UPDATE sections SET status = ? WHERE page_id = ?", [(status, i) for i in page_ids])

    def set_section_status(
        self, section_ids: Sequence[int], status: Status, *, confirm_unknown_license: bool = False
    ) -> None:
        """Set only these sections, leaving the page's own status alone.

        Section status is what export will read later: a page can be half approved, and only its
        approved sections are written to the corpus. Because of that, approving a section needs its
        page's tags exactly as approving the page does.
        """
        with self._write() as conn:
            if status == "approved":
                marks = ", ".join("?" * len(section_ids))
                page_ids = [
                    int(r[0])
                    for r in conn.execute(
                        f"SELECT DISTINCT page_id FROM sections WHERE id IN ({marks})",  # only "?" marks are joined in
                        list(section_ids),
                    )
                ]
                _require_approvable(conn, page_ids, confirm_unknown_license)
            conn.executemany("UPDATE sections SET status = ? WHERE id = ?", [(status, i) for i in section_ids])

    # --- tags -------------------------------------------------------------------------------------

    def set_page_tags(
        self, page_ids: Sequence[int], topics: Sequence[str], license: str | None, safety_tags: Sequence[str]
    ) -> list[int]:
        """Replace the tags on these pages and return the ids that were moved back to staged.

        A value outside the vocabulary raises tags.TagError before anything is written.

        Tags can be edited after approval, so the approval gate has a second half here: a page (or
        any of its sections) that is approved but would no longer pass tags.check_approval is set back
        to staged, in the same transaction as the tag change. Without it, clearing the tags of an
        approved page would leave an untagged, unlicensed page approved, and export reads that status.
        The tags are now a person's choice, so they stop being marked as coming from a preset.
        """
        checked_topics, checked_license, checked_safety = validate_tags(topics, license, safety_tags)
        new_tags = PageTags(checked_topics, checked_license, checked_safety)
        ids = list(dict.fromkeys(page_ids))
        marks = ", ".join("?" * len(ids))  # only "?" marks are joined in
        with self._write() as conn:
            # The old license decides whether an unknown one was already confirmed, so read it first.
            old_licenses = {
                int(r["id"]): r["license"]
                for r in conn.execute(f"SELECT id, license FROM pages WHERE id IN ({marks})", ids)
            }
            conn.executemany(
                "UPDATE pages SET topics = ?, license = ?, safety_tags = ?, tags_from_preset = 0 WHERE id = ?",
                [(json.dumps(checked_topics), checked_license, json.dumps(checked_safety), i) for i in ids],
            )
            holding_approval = [
                int(r["id"])
                for r in conn.execute(
                    f"SELECT id FROM pages WHERE id IN ({marks}) AND (status = 'approved' OR EXISTS"
                    " (SELECT 1 FROM sections WHERE sections.page_id = pages.id AND sections.status = 'approved'))"
                    " ORDER BY id",
                    ids,
                )
            ]
            moved = [i for i in holding_approval if not keeps_approval(new_tags, old_licenses[i])]
            conn.executemany("UPDATE pages SET status = 'staged' WHERE id = ? AND status = 'approved'", [(i,) for i in moved])
            conn.executemany(
                "UPDATE sections SET status = 'staged' WHERE page_id = ? AND status = 'approved'", [(i,) for i in moved]
            )
            return moved

    def _preset_columns(self, url: str) -> tuple[str, str | None, str, int]:
        """The tag columns for a new page: its host's preset if there is one, else empty."""
        host = (urlsplit(url).hostname or "").lower()
        preset = self._presets.get(host)
        if preset is None:
            return "[]", None, "[]", 0
        return json.dumps(preset.topics), preset.license, json.dumps(preset.safety_tags), 1

    # --- queries for the UI -----------------------------------------------------------------------

    def list_pages(
        self,
        *,
        status: Status | None = None,
        search: str | None = None,
        job_id: int | None = None,
        duplicates_only: bool = False,
        topic: str | None = None,
        license: str | None = None,
        untagged: bool = False,
        limit: int | None = 100,
        offset: int = 0,
    ) -> list[PageSummary]:
        """Pages in staging order. `limit=None` means all. `search` matches title, URL or text.

        `untagged` keeps the pages the approval rule would refuse: no topic, or no license yet.
        """
        where: list[str] = []
        params: list[str | int] = []
        if status is not None:
            where.append("status = ?")
            params.append(status)
        if job_id is not None:
            where.append("job_id = ?")
            params.append(job_id)
        if duplicates_only:
            where.append("(duplicate_of IS NOT NULL OR near_duplicate_of IS NOT NULL)")
        if topic is not None:
            where.append("EXISTS (SELECT 1 FROM json_each(pages.topics) WHERE value = ?)")
            params.append(topic)
        if license is not None:
            where.append("license = ?")
            params.append(license)
        if untagged:
            where.append("(json_array_length(topics) = 0 OR license IS NULL)")
        if search:
            # The user's text is a literal, not a pattern: escape LIKE's own wildcards so "50%" or
            # "a_b" match only themselves. Quotes need nothing, because the text is a parameter.
            like = "%" + re.sub(r"([\\%_])", r"\\\1", search) + "%"
            where.append("(title LIKE ? ESCAPE '\\' OR url LIKE ? ESCAPE '\\' OR markdown LIKE ? ESCAPE '\\')")
            params += [like, like, like]
        sql = f"SELECT {_SUMMARY_COLUMNS} FROM pages"
        if where:
            sql += " WHERE " + " AND ".join(where)  # only fixed fragments from above, never user text
        sql += " ORDER BY id LIMIT ? OFFSET ?"
        params += [-1 if limit is None else limit, offset]  # SQLite reads LIMIT -1 as no limit
        with self._connect() as conn:
            return [PageSummary(**_summary_fields(row)) for row in conn.execute(sql, params)]

    def get_page(self, page_id: int) -> PageDetail | None:
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {_SUMMARY_COLUMNS}, final_url, http_status, content_type, headers, markdown, content_hash"
                " FROM pages WHERE id = ?",
                (page_id,),
            ).fetchone()
            if row is None:
                return None
            sections = conn.execute(
                "SELECT id, page_id, position, heading, level, markdown, content_hash, status, duplicate_of"
                " FROM sections WHERE page_id = ? ORDER BY position",
                (page_id,),
            ).fetchall()
        fields = _summary_fields(row)
        fields["headers"] = json.loads(str(fields["headers"]))
        return PageDetail(**fields, sections=[StagedSection(**dict(s)) for s in sections])

    def approved_for_export(self) -> list[ExportablePage]:
        """Every page that holds at least one approved section, with only those sections.

        Section status is what counts, not the page's: a half approved page has approved sections and
        a page status of staged. Only reads. Whether the tags allow export is export.py's call.
        """
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT s.id, s.page_id, s.position, s.heading, s.level, s.markdown, s.content_hash, s.status, s.duplicate_of"
                " FROM sections s WHERE s.status = 'approved' ORDER BY s.page_id, s.position"
            ).fetchall()
            by_page: dict[int, list[StagedSection]] = {}
            for row in rows:
                by_page.setdefault(int(row["page_id"]), []).append(StagedSection(**dict(row)))
            pages = conn.execute(
                "SELECT id, url, title, fetched_at, topics, license, safety_tags FROM pages"
                f" WHERE id IN ({', '.join('?' * len(by_page))}) ORDER BY id",  # only "?" marks are joined in
                list(by_page),
            ).fetchall()
        return [
            ExportablePage(
                id=int(page["id"]), url=page["url"], title=page["title"], fetched_at=page["fetched_at"],
                topics=json.loads(page["topics"]), license=page["license"],
                safety_tags=json.loads(page["safety_tags"]), sections=by_page[int(page["id"])],
            )  # fmt: skip
            for page in pages
        ]

    def raw_html(self, page_id: int) -> str | None:
        """The stored page exactly as fetched. Kept apart from get_page so listing never loads it."""
        with self._connect() as conn:
            row = conn.execute("SELECT raw_html FROM pages WHERE id = ?", (page_id,)).fetchone()
        return None if row is None else str(row["raw_html"])

    def recent_jobs(self, limit: int = 20) -> list[Job]:
        """Newest first, without their events (a long crawl has hundreds)."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [Job(**dict(row)) for row in rows]

    def running_job_id(self) -> int | None:
        with self._connect() as conn:
            row = conn.execute("SELECT id FROM jobs WHERE status = 'running' ORDER BY id LIMIT 1").fetchone()
        return None if row is None else int(row["id"])

    def job(self, job_id: int) -> Job | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                return None
            events = conn.execute("SELECT * FROM job_events WHERE job_id = ? ORDER BY id", (job_id,)).fetchall()
        return Job(**dict(row), events=[JobEvent(**dict(e)) for e in events])

    def counts(self) -> dict[str, int]:
        """Pages by status. Every status is present, with 0 when none."""
        counts = {"staged": 0, "approved": 0, "rejected": 0}
        with self._connect() as conn:
            for row in conn.execute("SELECT status, COUNT(*) FROM pages GROUP BY status"):
                counts[row[0]] = row[1]
        return counts

    # --- crawl jobs -------------------------------------------------------------------------------

    def create_job(self, start_url: str, max_pages: int, max_depth: int) -> int:
        with self._write() as conn:
            cursor = conn.execute(
                "INSERT INTO jobs (start_url, max_pages, max_depth, created_at) VALUES (?, ?, ?, ?)",
                (start_url, max_pages, max_depth, self._now().isoformat()),
            )
            return int(cursor.lastrowid or 0)

    def add_job_event(self, job_id: int, url: str, kind: EventKind, reason: str = "") -> None:
        with self._write() as conn:
            conn.execute(
                "INSERT INTO job_events (job_id, url, kind, reason, at) VALUES (?, ?, ?, ?, ?)",
                (job_id, url, kind, reason, self._now().isoformat()),
            )

    def finish_job(self, job_id: int, status: JobStatus, message: str = "") -> None:
        with self._write() as conn:
            conn.execute(
                "UPDATE jobs SET status = ?, message = ?, finished_at = ? WHERE id = ?",
                (status, message, self._now().isoformat(), job_id),
            )

    def fail_running_jobs(self, message: str) -> int:
        """End every job still marked running. For server start: no crawl thread survives a restart,
        so a leftover running row is a dead crawl that would otherwise block new ones for good."""
        with self._write() as conn:
            cursor = conn.execute(
                "UPDATE jobs SET status = 'failed', message = ?, finished_at = ? WHERE status = 'running'",
                (message, self._now().isoformat()),
            )
            return cursor.rowcount


# --- the approval rule, applied ---------------------------------------------------------------------------


def _require_approvable(conn: sqlite3.Connection, page_ids: Sequence[int], confirm_unknown_license: bool) -> None:
    """Raise tags.ApprovalRefused unless every page has the tags the rule asks for. Writes nothing.

    Runs inside the caller's write transaction, so no tag can change between this check and the update.
    """
    marks = ", ".join("?" * len(page_ids))
    rows = conn.execute(
        f"SELECT id, topics, license, safety_tags, tags_from_preset FROM pages WHERE id IN ({marks})",  # only "?" marks are joined in
        list(page_ids),
    )
    tags = {
        int(row["id"]): PageTags(
            json.loads(row["topics"]), row["license"], json.loads(row["safety_tags"]), bool(row["tags_from_preset"])
        )
        for row in rows
    }
    check_approval(tags, confirm_unknown_license=confirm_unknown_license)


# --- duplicate flags ----------------------------------------------------------------------------------
# Flags are recomputed from the stored rows each time, not patched, so they cannot drift: the first
# row (lowest id) with a given hash is the original and every later one points at it.


def _flag_exact_pages(conn: sqlite3.Connection, hash_: str) -> list[int]:
    """Recompute the exact flags for one hash. Returns the ids of pages whose flag changed."""
    before = dict(conn.execute("SELECT id, duplicate_of FROM pages WHERE content_hash = ?", (hash_,)).fetchall())
    conn.execute(
        "UPDATE pages SET duplicate_of = NULLIF((SELECT MIN(x.id) FROM pages x WHERE x.content_hash = pages.content_hash), id)"
        " WHERE content_hash = ?",
        (hash_,),
    )
    after = conn.execute("SELECT id, duplicate_of FROM pages WHERE content_hash = ?", (hash_,)).fetchall()
    return [row["id"] for row in after if before.get(row["id"]) != row["duplicate_of"]]


def _flag_exact_sections(conn: sqlite3.Connection, hash_: str) -> None:
    conn.execute(
        "UPDATE sections SET duplicate_of = NULLIF((SELECT MIN(x.id) FROM sections x WHERE x.content_hash = sections.content_hash), id)"
        " WHERE content_hash = ?",
        (hash_,),
    )


def _near_dependents(conn: sqlite3.Connection, page_id: int) -> list[int]:
    """Pages whose near duplicate flag points at this one, and so go stale when its text changes."""
    return [r[0] for r in conn.execute("SELECT id FROM pages WHERE near_duplicate_of = ?", (page_id,))]


def _flag_near(conn: sqlite3.Connection, page_id: int) -> None:
    """Point the page at its most similar other page if they overlap by the configured threshold.

    Cost: this reads and shingles every other staged page, so staging n pages costs about n squared
    page reads. That is fine for the few thousand pages one person picks by hand. Past roughly ten
    thousand pages it would need MinHash signatures stored per page (and an index on them), so each
    new page is compared to a short fingerprint instead of every page's full text.
    """
    page = conn.execute("SELECT markdown, duplicate_of FROM pages WHERE id = ?", (page_id,)).fetchone()
    best_id: int | None = None
    best_score = 0.0
    if page["duplicate_of"] is None:  # an exact copy is already flagged, a second flag adds nothing
        mine = word_shingles(page["markdown"])
        threshold = config.PICKER_NEAR_DUPLICATE_THRESHOLD
        # Same hash means exact copy, so those are not candidates.
        others = conn.execute(
            "SELECT id, markdown FROM pages WHERE id != ? AND content_hash != (SELECT content_hash FROM pages WHERE id = ?)"
            " ORDER BY id",
            (page_id, page_id),
        )
        for other in others:
            score = jaccard(mine, word_shingles(other["markdown"]))
            if score >= threshold and score > best_score:  # ties keep the earlier page
                best_id, best_score = int(other["id"]), score
    conn.execute(
        "UPDATE pages SET near_duplicate_of = ?, near_duplicate_score = ? WHERE id = ?",
        (best_id, best_score if best_id is not None else None, page_id),
    )


# --- crawl job runner ---------------------------------------------------------------------------------


class _JobCache:
    """The cache a running job hands the fetcher: reads from staging, and writes nothing.

    The job stages every page itself, as its event arrives, so the page gets this job's id and its
    event in one place. A put here as well would clean each page twice. It remembers which URLs were
    served from staging so the job log can say that no request was made for them.
    """

    def __init__(self, staging: Staging) -> None:
        self._staging = staging
        self.hits: set[str] = set()

    def get(self, url: str) -> FetchedPage | None:
        page = self._staging.get(url)
        if page is not None:
            self.hits.add(url)
        return page

    def put(self, url: str, response: FetchedPage) -> None:
        return None


def run_crawl_job(
    staging: Staging,
    url: str,
    max_pages: int = config.PICKER_MAX_PAGES,
    max_depth: int = config.PICKER_MAX_DEPTH,
    *,
    fetcher_factory: Callable[[PageCache], Fetcher] = lambda cache: Fetcher(cache=cache),
    progress: Callable[[CrawlEvent, bool], None] | None = None,
    job_id: int | None = None,
) -> int:
    """Crawl `url` into staging and return the job id. The job ends done, blocked or failed.

    `job_id` is for a caller that made the job row first (the web server does, so it can answer the
    request with the id before the crawl thread has started). Without it the job is created here.

    `fetcher_factory` gets the cache to give the Fetcher; tests pass one built on the fake site.
    `progress` is called after each event is stored, with True when the page came from staging.
    A block is not an exception: the fetcher reports it as an event and the job ends as blocked.
    """
    if job_id is None:
        job_id = staging.create_job(url, max_pages, max_depth)
    cache = _JobCache(staging)
    block_reasons: list[str] = []

    def on_event(event: CrawlEvent) -> None:
        from_staging = False
        if isinstance(event, FetchedPage):
            from_staging = event.url in cache.hits
            if not from_staging:
                staging.stage(event, job_id=job_id)
            staging.add_job_event(job_id, event.url, "fetched", ALREADY_STAGED if from_staging else "")
        elif isinstance(event, Skipped):
            staging.add_job_event(job_id, event.url, "skipped", event.reason)
        elif isinstance(event, Blocked):
            block_reasons.append(event.reason)
            staging.add_job_event(job_id, event.url, "blocked", event.reason)
        if progress:
            progress(event, from_staging)

    try:
        with fetcher_factory(cache) as fetcher:
            fetcher.crawl(url, max_pages=max_pages, max_depth=max_depth, progress=on_event)
    except Exception as error:  # noqa: BLE001 - a job must always end in a recorded state, whatever broke
        staging.finish_job(job_id, "failed", f"{type(error).__name__}: {error}")
    else:
        if block_reasons:
            staging.finish_job(job_id, "blocked", block_reasons[0])
        else:
            staging.finish_job(job_id, "done")
    return job_id
