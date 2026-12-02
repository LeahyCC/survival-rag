"""HTTP API and page for the Corpus Picker. Start it with `rag picker`.

  GET  /                              the built picker page (web/dist/picker.html)
  GET  /picker/api/session            the CSRF token for this run of the server
  GET  /picker/api/counts             pages by status
  POST /picker/api/jobs               start a crawl {url, max_pages, max_depth}; 202 + job id, 409 if one is running
  GET  /picker/api/jobs               recent jobs
  GET  /picker/api/jobs/{id}          one job with its events
  GET  /picker/api/vocab              the topics, licenses and safety tags (one list, defined in tags.py)
  GET  /picker/api/pages              ?status &search &job &duplicates_only &topic &license &untagged &limit &offset
  GET  /picker/api/pages/{id}         one page with its sections
  GET  /picker/api/pages/{id}/original  the stored page, made safe to show in a sandboxed frame
  POST /picker/api/pages/status       {ids, status, confirm_unknown_license}: a page and all its sections
  POST /picker/api/sections/status    {ids, status, confirm_unknown_license}: only these sections
  POST /picker/api/pages/tags         {ids, topics, license, safety_tags}: set the tags on one or many pages;
                                      replies {counts, unapproved_page_ids} (approved pages set back to staged)
  GET  /picker/api/export             the corpus folder the export writes to
  POST /picker/api/export             {per, write_index, dry_run}: write the approved sections to the corpus
                                      folder (dry_run only reports); replies the report

Approving needs tags (see tags.py). A refused approval is a 409 whose body says which pages and why.

This file only wires HTTP to Staging. It is a separate app from `rag serve` and it holds scraped,
untrusted text, so the guards below run on every request before any route:

- Host check. A page on another site can point its own name at 127.0.0.1 (DNS rebinding) and then
  talk to this server as if it were that site. The browser still sends that site's name as the Host
  header, so refusing any Host that is not ours stops it.
- CSRF. Every change needs the per-run token in a header, and an Origin that is ours or absent. No
  CORS headers are ever sent, so another site's script can neither read the token nor send the header.
- Security headers on every response, so nothing is sniffed into a script and no address leaks out.
"""

import secrets
import threading
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, PositiveInt, field_validator, model_validator

from survival_rag import config
from survival_rag.picker.export import ExportError, ExportMode, default_corpus_dir, export_corpus
from survival_rag.picker.original import sanitize_original
from survival_rag.picker.staging import Job, Staging, Status, run_crawl_job
from survival_rag.picker.tags import (
    LICENSE_IDS,
    TOPIC_IDS,
    ApprovalRefused,
    TagError,
    validate_tags,
    vocabulary,
)

WEB_DIST = config.ROOT / "web" / "dist"
API = "/picker/api"

# The picker is for this PC only. Never 0.0.0.0: the staging database holds whole scraped pages.
LOCAL_HOST = "127.0.0.1"
TOKEN_HEADER = "X-Picker-Token"
_SAFE_METHODS = frozenset({"GET", "HEAD"})

# The app page may load only its own files. No inline script, no outside image, no frame of anything
# but itself (the original-page view), and nothing may frame the app.
APP_CSP = (
    "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "frame-ancestors 'none'; frame-src 'self'"
)
# For the stored page inside the iframe. This header is the layer that seals the document: `sandbox`
# with no allow- flags gives it an opaque origin and no scripts, forms or popups, whatever the iframe
# tag says. The frame itself uses sandbox="allow-same-origin" (see Preview.tsx), which grants nothing
# on top of this header. So `sandbox` must stay here and must never gain an allow- flag. Everything
# but inline styles and inline pictures is blocked, so the stored page cannot reach the network even
# if the sanitizer misses a tag.
#
# frame-ancestors names the two allowed origins and does not use 'self': with `sandbox` the document
# has an opaque origin, which 'self' does not match. The ancestor is our own app page, on one of the
# two hosts we accept.
def original_csp(port: int) -> str:
    return (
        "sandbox; default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
        f"frame-ancestors http://{LOCAL_HOST}:{port} http://localhost:{port}"
    )


# A "select all" is one page of results, so a request never needs more ids than that many rows of
# sections. The cap only stops a runaway request.
_MAX_IDS = 1000
_MAX_URL_CHARS = 2048
_MAX_SEARCH_CHARS = 200
_RECENT_JOBS = 20


@dataclass(frozen=True)
class CrawlRequest:
    job_id: int  # the job row already exists, so the request could be answered with this id
    url: str
    max_pages: int
    max_depth: int


StartJob = Callable[[Staging, CrawlRequest], None]


def start_in_thread(staging: Staging, request: CrawlRequest) -> None:
    """Run the crawl in a daemon thread, so the page can poll while it works and quitting the server
    does not wait for a crawl. A daemon thread dies with the process; `create_app` ends the leftover
    job row on the next start."""
    threading.Thread(
        target=run_crawl_job,
        args=(staging, request.url, request.max_pages, request.max_depth),
        kwargs={"job_id": request.job_id},
        daemon=True,
        name=f"picker-crawl-{request.job_id}",
    ).start()


class JobBody(BaseModel):
    url: str = Field(max_length=_MAX_URL_CHARS)
    max_pages: int = Field(default=config.PICKER_MAX_PAGES, ge=1, le=config.PICKER_MAX_PAGES_LIMIT)
    max_depth: int = Field(default=config.PICKER_MAX_DEPTH, ge=0, le=config.PICKER_MAX_DEPTH_LIMIT)

    @field_validator("url")
    @classmethod
    def http_address(cls, value: str) -> str:
        # The fetcher also refuses private addresses; this just turns "ftp://x" or "hello" into a
        # clear 422 before a job row is made.
        parts = urlsplit(value.strip())
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("Enter a full web address that starts with http:// or https://")
        return value.strip()


class StatusBody(BaseModel):
    ids: list[PositiveInt] = Field(min_length=1, max_length=_MAX_IDS)
    status: Status
    # Only for a license marked unknown. The page asks the person first, then sends true.
    confirm_unknown_license: bool = False


class TagsBody(BaseModel):
    ids: list[PositiveInt] = Field(min_length=1, max_length=_MAX_IDS)
    topics: list[str] = Field(max_length=len(TOPIC_IDS))
    license: str | None
    safety_tags: list[str] = Field(max_length=_MAX_IDS)

    @model_validator(mode="after")
    def in_the_vocabulary(self) -> "TagsBody":
        # The words are tags.py's to judge. A bad one is a 422 that says which and what is allowed.
        try:
            validate_tags(self.topics, self.license, self.safety_tags)
        except TagError as error:
            raise ValueError(str(error)) from error
        return self


class ExportBody(BaseModel):
    per: Literal["page", "section"] = "page"
    write_index: bool = True
    dry_run: bool = False


def create_app(
    staging: Staging,
    *,
    start_job: StartJob = start_in_thread,
    port: int = config.PICKER_PORT,
    web_dist: Path = WEB_DIST,
    corpus_dir: Path | None = None,
) -> FastAPI:
    app = FastAPI(title="survival-rag picker")
    token = secrets.token_urlsafe(32)  # new on every start, so a stale or guessed one never works
    allowed_hosts = {f"{LOCAL_HOST}:{port}", f"localhost:{port}"}
    original_csp_header = original_csp(port)
    start_lock = threading.Lock()
    export_lock = threading.Lock()  # two exports at once would race on the manifest
    corpus = corpus_dir if corpus_dir is not None else default_corpus_dir()
    # A crawl thread dies with the process, so a job still marked running now is a dead crawl, and
    # would answer 409 to every new crawl for good.
    staging.fail_running_jobs("Stopped: the picker was restarted during this crawl")

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        response = _refuse(request, token, allowed_hosts) or await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if "content-security-policy" not in response.headers:  # the original view sets its own
            response.headers["Content-Security-Policy"] = APP_CSP
        if response.headers.get("content-type", "").startswith("text/html"):
            response.headers["Cache-Control"] = "no-cache"  # a new build must load, as in server.py
        return response

    @app.get(f"{API}/session")
    def session() -> JSONResponse:
        return JSONResponse({"token": token}, headers={"Cache-Control": "no-store"})

    @app.get(f"{API}/counts")
    def counts() -> dict[str, int]:
        return staging.counts()

    @app.post(f"{API}/jobs", status_code=202)
    def start_crawl(body: JobBody) -> dict[str, int]:
        # The lock makes "is one running?" and "make the job" one step, so two quick clicks cannot
        # both start a crawl. One at a time keeps us polite to the site.
        with start_lock:
            if staging.running_job_id() is not None:
                raise HTTPException(409, "A crawl is already running. Wait for it to finish.")
            job_id = staging.create_job(body.url, body.max_pages, body.max_depth)
        try:
            start_job(staging, CrawlRequest(job_id, body.url, body.max_pages, body.max_depth))
        except Exception as error:  # noqa: BLE001 - whatever stopped the start, the job row must not stay "running"
            staging.finish_job(job_id, "failed", f"Could not start: {error}")
            raise HTTPException(500, "Could not start the crawl") from error
        return {"id": job_id}

    @app.get(f"{API}/jobs")
    def recent_jobs() -> list[dict[str, object]]:
        return [_job_json(job, with_events=False) for job in staging.recent_jobs(_RECENT_JOBS)]

    @app.get(API + "/jobs/{job_id}")
    def get_job(job_id: int) -> dict[str, object]:
        job = staging.job(job_id)
        if job is None:
            raise HTTPException(404, "No such job")
        return _job_json(job, with_events=True)

    @app.get(f"{API}/vocab")
    def vocab() -> dict[str, list[dict[str, str]]]:
        return vocabulary()

    @app.get(f"{API}/pages")
    def list_pages(
        status: Status | None = None,
        search: str | None = Query(default=None, max_length=_MAX_SEARCH_CHARS),
        job: int | None = None,
        duplicates_only: bool = False,
        topic: str | None = Query(default=None, max_length=_MAX_SEARCH_CHARS),
        license: str | None = Query(default=None, max_length=_MAX_SEARCH_CHARS),
        untagged: bool = False,
        limit: int = Query(default=config.PICKER_PAGE_SIZE, ge=1, le=config.PICKER_PAGE_SIZE_MAX),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, object]:
        # A word outside the vocabulary is a typo, not "no pages": say so.
        if topic is not None and topic not in TOPIC_IDS:
            raise HTTPException(422, f'Unknown topic "{topic}". Choose from: {", ".join(TOPIC_IDS)}')
        if license is not None and license not in LICENSE_IDS:
            raise HTTPException(422, f'Unknown license "{license}". Choose from: {", ".join(LICENSE_IDS)}')
        # One row more than asked, to know whether a next page exists without a second count query.
        rows = staging.list_pages(
            status=status, search=search or None, job_id=job, duplicates_only=duplicates_only,
            topic=topic, license=license, untagged=untagged, limit=limit + 1, offset=offset,
        )  # fmt: skip
        return {"pages": [asdict(row) for row in rows[:limit]], "has_more": len(rows) > limit}

    @app.get(API + "/pages/{page_id}")
    def get_page(page_id: int) -> dict[str, object]:
        page = staging.get_page(page_id)
        if page is None:
            raise HTTPException(404, "No such page")
        detail = asdict(page)
        del detail["headers"]  # what the site sent back is not something the page needs to show
        return detail

    @app.get(API + "/pages/{page_id}/original")
    def original(page_id: int) -> Response:
        raw_html = staging.raw_html(page_id)
        if raw_html is None:
            raise HTTPException(404, "No such page")
        return Response(
            sanitize_original(raw_html),
            media_type="text/html; charset=utf-8",
            headers={"Content-Security-Policy": original_csp_header},
        )

    @app.post(f"{API}/pages/status", response_model=None)
    def set_pages(body: StatusBody) -> dict[str, int] | JSONResponse:
        try:
            staging.set_page_status(body.ids, body.status, confirm_unknown_license=body.confirm_unknown_license)
        except ApprovalRefused as refusal:
            return _refused(refusal)
        return staging.counts()

    @app.post(f"{API}/sections/status", response_model=None)
    def set_sections(body: StatusBody) -> dict[str, int] | JSONResponse:
        try:
            staging.set_section_status(body.ids, body.status, confirm_unknown_license=body.confirm_unknown_license)
        except ApprovalRefused as refusal:
            return _refused(refusal)
        return staging.counts()

    @app.post(f"{API}/pages/tags")
    def set_tags(body: TagsBody) -> dict[str, object]:
        # Approved pages whose new tags no longer allow approval are set back to staged. Say which, so
        # the page can tell the person instead of leaving them to find out at export.
        unapproved = staging.set_page_tags(body.ids, body.topics, body.license, body.safety_tags)
        return {"counts": staging.counts(), "unapproved_page_ids": unapproved}

    @app.get(f"{API}/export")
    def export_target() -> dict[str, str]:
        return {"corpus_dir": str(corpus)}

    @app.post(f"{API}/export")
    def export(body: ExportBody) -> dict[str, object]:
        per: ExportMode = body.per
        try:
            with export_lock:
                report = export_corpus(staging, corpus, per=per, write_index=body.write_index, dry_run=body.dry_run)
        except ExportError as error:
            raise HTTPException(500, f"Export stopped before writing anything: {error}") from error
        return report.to_dict()

    @app.get("/")
    def index() -> FileResponse:
        page = web_dist / "picker.html"
        if not page.exists():
            raise HTTPException(404, "The picker page is not built. Run: npm --prefix web run build")
        return FileResponse(page)

    # Only the shared asset folder, never the whole dist: the main app's index.html is not ours to serve.
    if (web_dist / "assets").exists():
        app.mount("/assets", StaticFiles(directory=web_dist / "assets"), name="assets")
    return app


def _refuse(request: Request, token: str, allowed_hosts: set[str]) -> JSONResponse | None:
    """The reason to turn a request away before any route sees it, or None to let it through."""
    if request.headers.get("host", "").lower() not in allowed_hosts:
        return JSONResponse({"detail": "Bad Host header"}, status_code=400)
    if request.method in _SAFE_METHODS:
        return None
    origin = request.headers.get("origin")
    # The Host header was just checked, so building our own origin from it is safe.
    if origin is not None and origin != f"http://{request.headers['host']}":
        return JSONResponse({"detail": "Foreign origin"}, status_code=403)
    # compare_digest: the check takes the same time wherever the strings first differ. Bytes, because
    # it refuses a str with a non-ASCII character, and a header can hold one.
    sent = request.headers.get(TOKEN_HEADER, "").encode()
    if not secrets.compare_digest(sent, token.encode()):
        return JSONResponse({"detail": "Missing or wrong token"}, status_code=403)
    return None


def _refused(refusal: ApprovalRefused) -> JSONResponse:
    """The 409 for a refused approval. `detail` is a sentence for the page to show as it is, and the
    lists let it say which pages, so the person can go and tag them."""
    return JSONResponse(
        {
            "detail": str(refusal),
            "reason": refusal.reason,
            "untagged_page_ids": refusal.untagged_page_ids,
            "unknown_license_page_ids": refusal.unknown_license_page_ids,
        },
        status_code=409,
    )


def _job_json(job: Job, *, with_events: bool) -> dict[str, object]:
    data = asdict(job)
    if not with_events:
        del data["events"]
    return data
