"""Mirror survivorlibrary.com: one ZIP per category, PDFs kept, ZIPs deleted.

  LIBRARY_DIR/
    zips/<category>.zip.part   while downloading (resumed with an HTTP Range request)
    pdfs/<category>/*.pdf      after extraction
    pdfs/<category>/.done      marker: this category is complete, skip it next time

Polite by design: a few downloads at a time (DOWNLOAD_WORKERS), a pause between pages, and the
ZIPs the site itself offers for bulk download instead of ~11,500 single-file requests.
"""

import re
import shutil
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import httpx

from survival_rag import config

BASE = "https://www.survivorlibrary.com"
INDEX_URL = f"{BASE}/index.php/main-category-index/"
PAUSE_SECONDS = 1.0  # between page requests
# The site sends each download at ~0.75 MB/s, so one at a time takes ~3 days for 183 GB.
# Three at a time (~1 day) was Colin's call on 2026-12-01, weighed against load on a volunteer-run site.
DOWNLOAD_WORKERS = 3
CHUNK_BYTES = 1024 * 1024
RETRIES = 6  # tries per category before it is logged as FAIL
RETRY_WAIT_SECONDS = 30  # waits grow: 30 s, 60 s, 90 s ...
HEADERS = {"User-Agent": config.USER_AGENT}

# The ZIP link on each category page is unquoted: <a href=https://.../library/Canning.ZIP ...>
_ZIP_LINK = re.compile(r"""href=["']?(https://www\.survivorlibrary\.com/library/[^"'\s>]+\.zip)""", re.I)
_CATEGORY_LINK = re.compile(r'href="https://www\.survivorlibrary\.com/index\.php/(library-[a-z0-9_-]+)/"')
# Book year from a filename like "war_time_bread_and_cakes-1918.pdf"
_YEAR = re.compile(r"[-_](1[5-9]\d\d|20\d\d)(?=[-_.])")


@dataclass(frozen=True)
class LibraryBook:
    path: Path
    category: str
    title: str
    year: int | None


def pdf_dir() -> Path:
    return config.LIBRARY_DIR / "pdfs"


def fetch_library(only: list[str] | None = None, workers: int = DOWNLOAD_WORKERS) -> None:
    if not config.LIBRARY_DIR.drive or not Path(config.LIBRARY_DIR.anchor).exists():
        raise SystemExit(f"{config.LIBRARY_DIR.anchor} is not available. Set RAG_LIBRARY_DIR.")
    (config.LIBRARY_DIR / "zips").mkdir(parents=True, exist_ok=True)
    pdf_dir().mkdir(parents=True, exist_ok=True)

    # One httpx client is safe to share between threads; it pools the connections.
    with httpx.Client(headers=HEADERS, timeout=120, follow_redirects=True) as client:
        categories = category_slugs(client.get(INDEX_URL).text)
        if only:
            categories = [c for c in categories if c.removeprefix("library-") in only]
        _log(f"{len(categories)} categories -> {config.LIBRARY_DIR}, {workers} at a time")
        jobs = [(f"[{n}/{len(categories)}]", slug) for n, slug in enumerate(categories, start=1)]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(lambda job: _fetch_category(client, *job), jobs))


def _fetch_category(client: httpx.Client, tag: str, slug: str) -> None:
    name = slug.removeprefix("library-")
    if (pdf_dir() / name / ".done").exists():
        _log(f"{tag} have  {name}")
        return
    for attempt in range(1, RETRIES + 1):
        time.sleep(PAUSE_SECONDS)
        try:
            zip_url = find_zip_url(client.get(f"{BASE}/index.php/{slug}/").text)
            if zip_url is None:
                _log(f"{tag} SKIP  {name}: no ZIP on the page")
                return
            zip_path = download(client, zip_url, config.LIBRARY_DIR / "zips" / f"{name}.zip")
            count = extract_pdfs(zip_path, pdf_dir() / name)
            break
        except (httpx.HTTPError, zipfile.BadZipFile, OSError) as error:
            # The site drops about a third of long downloads (timeouts, connection resets).
            # download() resumes the .part file, so each try continues where the last one stopped.
            if attempt == RETRIES:
                # Keep going: one bad category should not stop a 183 GB run. Rerun to retry it.
                _log(f"{tag} FAIL  {name}: {error}")
                return
            wait = RETRY_WAIT_SECONDS * attempt
            _log(f"{tag} retry {name} in {wait}s ({attempt}/{RETRIES - 1}): {error}")
            time.sleep(wait)
    (pdf_dir() / name / ".done").write_text(zip_url, encoding="utf-8")
    zip_path.unlink()
    _log(f"{tag} done  {name}: {count} PDFs")


def _log(line: str) -> None:
    """One write per line: print() writes the text and the newline separately, so lines from
    parallel downloads ran together ("airships[4/170] have ...")."""
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def category_slugs(index_html: str) -> list[str]:
    return sorted(set(_CATEGORY_LINK.findall(index_html)))


def find_zip_url(category_html: str) -> str | None:
    match = _ZIP_LINK.search(category_html)
    return match.group(1) if match else None


def download(client: httpx.Client, url: str, target: Path) -> Path:
    """Download to target.part, resuming a partial file. Returns the finished path."""
    part = target.with_name(target.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={have}-"} if have else {}
    with client.stream("GET", url, headers=headers) as response:
        if response.status_code == 416:  # nothing left to fetch: the part file is complete
            part.replace(target)
            return target
        response.raise_for_status()
        if have and response.status_code != 206:  # server ignored the Range: start over
            have = 0
        total = have + int(response.headers.get("content-length", 0))
        with part.open("ab" if have else "wb") as out:
            done, last_report = have, time.monotonic()
            for block in response.iter_bytes(CHUNK_BYTES):
                out.write(block)
                done += len(block)
                if time.monotonic() - last_report > 30:
                    _log(f"    {target.stem}: {done / 2**20:,.0f} / {total / 2**20:,.0f} MB")
                    last_report = time.monotonic()
    part.replace(target)  # replace, not rename: rename fails on Windows if target exists
    return target


def extract_pdfs(zip_path: Path, out_dir: Path) -> int:
    """Copy only the PDFs out of the ZIP, flattened into out_dir.

    The ZIP is downloaded data, so member names are never trusted as paths:
    only the base name is used (no "../" escapes), and anything that is not a PDF is ignored.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    with zipfile.ZipFile(zip_path) as archive:
        for member in archive.infolist():
            name = Path(member.filename.replace("\\", "/")).name
            if member.is_dir() or not name.lower().endswith(".pdf"):
                continue
            target = out_dir / safe_name(name)
            if not (target.exists() and target.stat().st_size == member.file_size):
                with archive.open(member) as source, target.open("wb") as dest:
                    shutil.copyfileobj(source, dest, CHUNK_BYTES)  # reading checks each file's CRC
            count += 1
    return count


def safe_name(name: str) -> str:
    """Windows-safe file name."""
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "unnamed.pdf"


def book_year(file_name: str) -> int | None:
    match = _YEAR.search(file_name)
    return int(match.group(1)) if match else None


# "Copyright © 1996, 1997, 1998", "COPYRIGHT, 1914, BY", "(c) 1986": the mark, a few non-digits,
# then a run of years. Other years on the first pages are noise: books cite history ("1600"),
# and scans carry download stamps ("3/30/2002" on a 1986 book).
_COPYRIGHT = re.compile(r"(?:copyright\b|copr\.|©|\(c\))\D{0,40}?((?:(?:1[6-9]|20)\d\d\W{1,3}){0,5}(?:1[6-9]|20)\d\d)\b", re.I)
_FOUR_DIGITS = re.compile(r"\d{4}")


def year_from_copyright(text: str) -> int | None:
    """The latest copyright year in the text, which is usually the edition being read. Checked by
    hand on 2026-12-03: it dates 26 of 228 undated library books, each in the right era. One is a
    little late: Nuclear War Survival Skills (1987) gets 2000, from its web copy's footer."""
    years = [int(y) for m in _COPYRIGHT.finditer(text) for y in _FOUR_DIGITS.findall(m.group(1))]
    return max(years) if years else None


def book_title(file_name: str) -> str:
    stem = Path(file_name).stem
    stem = _YEAR.sub("", stem + ".").rstrip(".")
    return re.sub(r"[_-]+", " ", stem).strip().title()


def list_books() -> list[LibraryBook]:
    """Every PDF in finished categories."""
    if not pdf_dir().exists():
        return []
    books = []
    for category in sorted(p for p in pdf_dir().iterdir() if (p / ".done").exists()):
        for pdf in sorted(category.glob("*.pdf")):
            books.append(LibraryBook(pdf, category.name, book_title(pdf.name), book_year(pdf.name)))
    return books
