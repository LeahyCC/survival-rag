import zipfile
from pathlib import Path

import httpx

from survival_rag import config, library
from survival_rag.library import book_title, book_year, category_slugs, extract_pdfs, find_zip_url, year_from_copyright


def test_find_zip_url_handles_the_unquoted_link():
    html = '<td>Canning.ZIP</td><td><a href=https://www.survivorlibrary.com/library/Canning.ZIP target=blank download>'
    assert find_zip_url(html) == "https://www.survivorlibrary.com/library/Canning.ZIP"
    assert find_zip_url("<p>no zip here</p>") is None


def test_category_slugs_only_takes_library_pages():
    html = (
        '<a href="https://www.survivorlibrary.com/index.php/library-canning/">'
        '<a href="https://www.survivorlibrary.com/index.php/cart/">'
        '<a href="https://www.survivorlibrary.com/index.php/library-canning/">'
    )
    assert category_slugs(html) == ["library-canning"]


def test_book_year_and_title_from_file_name():
    assert book_year("war_time_bread_and_cakes-1918.pdf") == 1918
    assert book_title("war_time_bread_and_cakes-1918.pdf") == "War Time Bread And Cakes"
    assert book_year("canning-principles.pdf") is None


def test_extract_keeps_only_pdfs_and_blocks_path_escapes(tmp_path: Path):
    zip_path = tmp_path / "x.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("Canning/book-1917.pdf", b"%PDF-1.4 a")
        archive.writestr("../../escape.pdf", b"%PDF-1.4 b")
        archive.writestr("run_me.exe", b"MZ")
    out = tmp_path / "out"
    assert extract_pdfs(zip_path, out) == 2
    assert sorted(p.name for p in out.iterdir()) == ["book-1917.pdf", "escape.pdf"]
    assert not (tmp_path.parent / "escape.pdf").exists()


def test_a_dropped_download_is_retried_and_finishes(tmp_path: Path, monkeypatch):
    # The site drops long downloads. One drop should cost a retry, not a FAIL.
    monkeypatch.setattr(config, "LIBRARY_DIR", tmp_path)
    monkeypatch.setattr(library, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(library, "RETRY_WAIT_SECONDS", 0)
    zip_path = tmp_path / "canning.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("book-1917.pdf", b"%PDF-1.4 a")

    calls: list[str] = []

    def flaky_download(client: object, url: str, target: Path) -> Path:
        calls.append(url)
        if len(calls) == 1:
            raise httpx.ReadTimeout("The read operation timed out")
        return zip_path

    class FakeClient:
        def get(self, url: str) -> httpx.Response:
            return httpx.Response(200, text="<a href=https://www.survivorlibrary.com/library/Canning.ZIP>")

    monkeypatch.setattr(library, "download", flaky_download)
    library._fetch_category(FakeClient(), "[1/1]", "library-canning")  # type: ignore[arg-type]

    assert len(calls) == 2
    assert (tmp_path / "pdfs" / "canning" / ".done").exists()
    assert (tmp_path / "pdfs" / "canning" / "book-1917.pdf").exists()


def test_year_from_copyright_takes_the_latest_year_of_the_edition():
    # Real lines from library books (2026-12-03).
    assert year_from_copyright("Copyright (c) 1996, 1997, 1998. Alan T. Hagan") == 1998
    assert year_from_copyright("Charles Scribner's Sons 1916\nCOPYRIGHT, 1914, BY CHARLES SCRIBNER'S SONS") == 1914
    assert year_from_copyright("Copyright © 2009, 1999 by Carol Ann Rinzler") == 2009


def test_year_from_copyright_ignores_other_years():
    assert year_from_copyright("First described in 1600. Printed [3/30/2002 12:39:12 PM]") is None
    # "copyrighted" is not a copyright notice; here it was followed by "First printing May 1987".
    assert year_from_copyright('along with the copyrighted material."\nFirst printing May 1987') is None
