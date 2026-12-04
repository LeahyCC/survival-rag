"""Command line: rag fetch | ocr | ingest | twins | search | ask | picker-crawl | picker-clean | picker-list | picker | picker-export."""

import argparse
import io
import re
import sys
from pathlib import Path
from typing import cast
from urllib.parse import urlsplit

from survival_rag import ask, config
from survival_rag.store import Index


def main() -> None:
    # Windows consoles default to cp1252, which crashes on symbols like the minus sign in the PDFs.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="rag", description="Offline survival RAG")
    commands = parser.add_subparsers(dest="command", required=True)

    fetch = commands.add_parser("fetch", help="download the PDFs in sources.toml")
    fetch.add_argument("--force", action="store_true", help="download again even if present")

    library = commands.add_parser("fetch-library", help="mirror survivorlibrary.com (~183 GB) to LIBRARY_DIR")
    library.add_argument("categories", nargs="*", help="only these, e.g. food canning (default: all)")
    library.add_argument("--workers", type=int, default=3, help="downloads at a time (default 3)")

    commands.add_parser("ingest", help="chunk and embed every PDF into the index")

    ocr = commands.add_parser("ocr", help="read scanned books with Tesseract and save the text for ingest")
    ocr.add_argument("--workers", type=int, default=config.OCR_WORKERS, help=f"pages read at once (default {config.OCR_WORKERS})")

    twins = commands.add_parser("twins", help="find library books that copy an official guide (run after ingest)")
    twins.add_argument("--top", type=int, default=10, help="how many books to list (default 10)")

    search = commands.add_parser("search", help="show the chunks a question retrieves (no LLM)")
    search.add_argument("question", nargs="+")
    search.add_argument("-k", type=int, default=config.TOP_K)

    ask_cmd = commands.add_parser("ask", help="answer a question (no question = chat loop)")
    ask_cmd.add_argument("question", nargs="*")

    evaluate = commands.add_parser("eval", help="score search and answers on evals/questions.toml")
    evaluate.add_argument("--search-only", action="store_true", help="skip the LLM (seconds, not minutes)")
    evaluate.add_argument("--only", metavar="ID", help="run one case")

    serve = commands.add_parser("serve", help="run the web app and API")
    serve.add_argument("--port", type=int, default=8000)

    crawl = commands.add_parser("picker-crawl", help="crawl one site politely and stage the pages (Corpus Picker, steps 1 and 3)")
    crawl.add_argument("url")
    crawl.add_argument("--max-pages", type=int, default=config.PICKER_MAX_PAGES)
    crawl.add_argument("--max-depth", type=int, default=config.PICKER_MAX_DEPTH)
    crawl.add_argument("--save-dir", type=Path, help="also write each page's HTML into this folder")

    clean = commands.add_parser("picker-clean", help="clean one saved HTML page to markdown and show its sections (Corpus Picker, step 2)")
    clean.add_argument("file", type=Path)
    clean.add_argument("--url", default="", help="the page's address, used to make relative links absolute")

    listing = commands.add_parser("picker-list", help="list the staged pages and counts by status (Corpus Picker, step 3)")
    listing.add_argument("--status", choices=("staged", "approved", "rejected"))
    listing.add_argument("--search", help="only pages whose title, URL or text contains this")

    picker = commands.add_parser("picker", help="run the Corpus Picker web page (step 4)")
    picker.add_argument("--port", type=int, default=config.PICKER_PORT)

    export = commands.add_parser("picker-export", help="write the approved sections to the corpus folder (Corpus Picker, step 6)")
    export.add_argument("--per", choices=("page", "section"), default="page", help="one file per page (default) or per section")
    export.add_argument("--no-index", action="store_true", help="do not write index.jsonl")
    export.add_argument("--dry-run", action="store_true", help="show what would change and write nothing")

    args = parser.parse_args()
    if args.command == "fetch":
        from survival_rag.sources import fetch_all

        fetch_all(force=args.force)
    elif args.command == "fetch-library":
        from survival_rag.library import fetch_library

        fetch_library(only=args.categories or None, workers=args.workers)
    elif args.command == "ingest":
        from survival_rag.ingest import build_index

        build_index()
    elif args.command == "ocr":
        from survival_rag.ocr import run_ocr

        run_ocr(args.workers)
    elif args.command == "twins":
        from survival_rag.twins import report

        report(args.top)
    elif args.command == "search":
        _search(" ".join(args.question), args.k)
    elif args.command == "ask":
        _ask(" ".join(args.question))
    elif args.command == "eval":
        from survival_rag.evals import run

        run(search_only=args.search_only, only=args.only)
    elif args.command == "serve":
        import uvicorn

        from survival_rag.server import create_app

        # 127.0.0.1 only: the app is for this PC, not the network.
        print(f"Open http://127.0.0.1:{args.port}")
        uvicorn.run(create_app(), host="127.0.0.1", port=args.port)
    elif args.command == "picker-crawl":
        _picker_crawl(args.url, args.max_pages, args.max_depth, args.save_dir)
    elif args.command == "picker-clean":
        _picker_clean(args.file, args.url)
    elif args.command == "picker-list":
        _picker_list(args.status, args.search)
    elif args.command == "picker":
        _picker(args.port)
    elif args.command == "picker-export":
        _picker_export(args.per, not args.no_index, args.dry_run)


def _search(question: str, k: int) -> None:
    for n, hit in enumerate(ask.retrieve(Index(), question, k), start=1):
        preview = hit.chunk.text[:300].replace("\n", " ")
        print(f"\n[{n}] score {hit.score:.3f}  {ask.source_label(hit)}\n    {preview}...")


def _ask(question: str) -> None:
    index = Index()
    if question:
        _answer_one(index, question)
        return
    print("Ask a question (blank line to quit).")
    while question := input("\n> ").strip():
        _answer_one(index, question)


def _answer_one(index: Index, question: str) -> None:
    hits = ask.retrieve(index, question)
    print()
    for text in ask.answer(question, hits):
        print(text, end="", flush=True)
    print("\n\nSources:")
    for n, hit in enumerate(hits, start=1):
        print(f"  [{n}] {ask.source_label(hit)}  (score {hit.score:.2f})")


def _picker_crawl(url: str, max_pages: int, max_depth: int, save_dir: Path | None) -> None:
    from survival_rag.picker.fetch import Blocked, CrawlEvent, FetchedPage, Skipped
    from survival_rag.picker.staging import DB_NAME, Staging, run_crawl_job

    if save_dir:
        save_dir.mkdir(parents=True, exist_ok=True)
    saved = 0

    def show(event: CrawlEvent, from_staging: bool) -> None:
        nonlocal saved
        if isinstance(event, FetchedPage):
            origin = "STAGED " if from_staging else ""  # already in the database, so no request was made
            print(f"{origin}{event.status}  {event.size:>9,} B  {event.final_url}")
            if save_dir:
                saved += 1
                # The URL decides the file name, so keep only safe characters; the counter keeps names unique.
                slug = re.sub(r"[^A-Za-z0-9._-]+", "_", urlsplit(event.final_url)._replace(scheme="").geturl()).strip("_")
                (save_dir / f"{saved:03d}-{slug[:100]}.html").write_text(event.html, encoding="utf-8")
        elif isinstance(event, Skipped):
            print(f"SKIP  {event.reason}  {event.url}")
        elif isinstance(event, Blocked):
            print(f"BLOCKED  {event.status or '-'}  {event.reason}  {event.url}")

    staging = Staging(config.PICKER_STAGING_DIR / DB_NAME)
    job_id = run_crawl_job(staging, url, max_pages, max_depth, progress=show)
    job = staging.job(job_id)
    assert job is not None  # we just made it
    kinds = [e.kind for e in job.events]
    requested = sum(1 for e in job.events if e.kind == "fetched" and e.reason == "")
    print(
        f"{kinds.count('fetched')} pages ({requested} requested, {kinds.count('fetched') - requested} already staged), "
        f"{kinds.count('skipped')} skipped, {kinds.count('blocked')} blocked"
    )
    print(f"Job {job.id} {job.status}" + (f": {job.message}" if job.message else ""))
    if job.status in ("blocked", "failed"):
        raise SystemExit(1)


def _picker(port: int) -> None:
    import uvicorn

    from survival_rag.picker.server import LOCAL_HOST, create_app
    from survival_rag.picker.staging import DB_NAME, Staging

    staging = Staging(config.PICKER_STAGING_DIR / DB_NAME)
    # LOCAL_HOST only: the page holds whole scraped pages and is for this PC, not the network.
    print(f"Open http://{LOCAL_HOST}:{port}", flush=True)  # flush: uvicorn takes over before a pipe would show it
    uvicorn.run(create_app(staging, port=port), host=LOCAL_HOST, port=port)


def _picker_export(per: str, write_index: bool, dry_run: bool) -> None:
    from survival_rag.picker.export import ExportMode, ExportReport, default_corpus_dir, export_corpus
    from survival_rag.picker.staging import DB_NAME, Staging

    staging = Staging(config.PICKER_STAGING_DIR / DB_NAME)
    report: ExportReport = export_corpus(
        staging, default_corpus_dir(), per=cast(ExportMode, per), write_index=write_index, dry_run=dry_run
    )
    groups = (
        ("written", report.written), ("unchanged", report.unchanged), ("removed", report.removed),
        ("kept", report.kept), ("skipped", report.skipped),
    )  # fmt: skip
    if dry_run:
        print("Dry run: nothing is written, removed or created. These are the actions it would take.")
    for name, items in groups:
        for item in items:
            print(f"{name:<9} {item.path}  ({item.reason})")
    print(", ".join(f"{name} {len(items)}" for name, items in groups))
    print(f"Corpus folder: {report.corpus_dir}")


def _picker_list(status: str | None, search: str | None) -> None:
    from survival_rag.picker.staging import DB_NAME, Staging, Status

    staging = Staging(config.PICKER_STAGING_DIR / DB_NAME)
    for page in staging.list_pages(status=cast(Status | None, status), search=search, limit=None):
        flags = []
        if page.duplicate_of is not None:
            flags.append(f"dup of {page.duplicate_of}")
        if page.near_duplicate_of is not None:
            flags.append(f"near {page.near_duplicate_of} ({page.near_duplicate_score:.2f})")
        print(f"{page.id:>4}  {page.status:<8}  {', '.join(flags) or '-':<18}  {page.title}  {page.url}")
    counts = staging.counts()
    print(", ".join(f"{name} {count}" for name, count in counts.items()))


def _picker_clean(file: Path, url: str) -> None:
    from survival_rag.picker.clean import clean_page

    # errors="replace": a saved page with a stray bad byte should still show, not crash the check.
    page = clean_page(file.read_text(encoding="utf-8", errors="replace"), url)
    print(f"Title: {page.title}")
    for section in page.sections:
        name = section.heading or "(intro)"
        print(f"  {section.position:>2}  h{section.level} {name}  {len(section.markdown.splitlines())} lines")
    print()
    print(page.markdown)
