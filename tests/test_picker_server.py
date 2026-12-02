"""The picker web API: every request goes through the guards, and the fake site stands in for the web.

Nothing here touches the network or the configured staging folder: each test has its own database under
tmp_path and a crawl runs synchronously against the fakes in picker_fakes.py.
"""

import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from picker_fakes import html, make
from survival_rag import cli, config
from survival_rag.picker import server, tags
from survival_rag.picker.fetch import FetchedPage
from survival_rag.picker.server import API, APP_CSP, TOKEN_HEADER, CrawlRequest, create_app, original_csp
from survival_rag.picker.staging import Staging, run_crawl_job

FIXTURES = Path(__file__).parent / "fixtures"
PORT = 8001
HOST = f"127.0.0.1:{PORT}"
BASE = "https://www.example.com"

# A page with two h2 sections, so detail has sections to show and tick.
SECTIONED = (
    "<html><head><title>Water</title></head><body><main><h1>Water</h1>"
    "<p>Intro words about water in an emergency.</p>"
    "<h2>Boiling</h2><p>Boil it for one full minute at a rolling boil before drinking.</p>"
    "<h2>Storing</h2><p>Keep it in clean food grade containers away from sunlight.</p>"
    "</main></body></html>"
)


class Site:
    """The fake web for one test, and the start_job that crawls it. `held` collects requests when asked
    not to run them, to look at the 409 while a crawl is still going."""

    def __init__(self, routes: dict[str, httpx.Response], hold: bool = False) -> None:
        self.routes = routes
        self.hold = hold
        self.held: list[tuple[Staging, CrawlRequest]] = []

    def start(self, staging: Staging, request: CrawlRequest) -> None:
        if self.hold:
            self.held.append((staging, request))
        else:
            self.run(staging, request)

    def run(self, staging: Staging, request: CrawlRequest) -> None:
        run_crawl_job(
            staging, request.url, request.max_pages, request.max_depth, job_id=request.job_id,
            fetcher_factory=lambda cache: make(self.routes, cache=cache)[0],
        )  # fmt: skip


@pytest.fixture
def staging(tmp_path: Path) -> Staging:
    return Staging(tmp_path / "db" / "picker.db")


@pytest.fixture
def site() -> Site:
    return Site({"/": html("/p2", title="First"), "/p2": html(title="Second")})


def build_client(staging: Staging, site: Site, tmp_path: Path) -> TestClient:
    # base_url sets the Host header: TestClient's default "testserver" is exactly what the Host check refuses.
    return TestClient(
        create_app(staging, start_job=site.start, port=PORT, web_dist=tmp_path / "dist"),
        base_url=f"http://{HOST}",
    )


@pytest.fixture
def client(staging: Staging, site: Site, tmp_path: Path) -> TestClient:
    return build_client(staging, site, tmp_path)


def token_of(client: TestClient) -> str:
    return str(client.get(f"{API}/session").json()["token"])


@pytest.fixture
def post(client: TestClient) -> Callable[..., httpx.Response]:
    """POST with the token, the way the page does it."""
    token = token_of(client)

    def send(path: str, body: object) -> httpx.Response:
        return client.post(f"{API}/{path}", json=body, headers={TOKEN_HEADER: token})

    return send


def fetched(url: str, body: str) -> FetchedPage:
    return FetchedPage(
        url=url, final_url=url, status=200, content_type="text/html; charset=utf-8", headers={},
        html=body, size=len(body.encode()), fetched_at=datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
    )  # fmt: skip


# --- Host check ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("host", [HOST, f"localhost:{PORT}", f"LOCALHOST:{PORT}"])
def test_own_hosts_are_accepted(client: TestClient, host: str) -> None:
    assert client.get(f"{API}/counts", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize(
    "host",
    ["evil.example", f"evil.example:{PORT}", "127.0.0.1", "127.0.0.1:8000", f"127.0.0.1.evil.example:{PORT}", f"0.0.0.0:{PORT}", ""],
)
def test_any_other_host_is_a_400_even_on_a_plain_read(client: TestClient, host: str) -> None:
    # This is the DNS rebinding case: a site's own name pointed at 127.0.0.1 still sends its name as Host.
    response = client.get(f"{API}/session", headers={"Host": host})
    assert response.status_code == 400
    assert "token" not in response.text


def test_bad_host_is_refused_before_the_token_is_looked_at(client: TestClient) -> None:
    response = client.post(f"{API}/pages/status", json={"ids": [1], "status": "approved"}, headers={"Host": "evil.example"})
    assert response.status_code == 400


def test_the_page_itself_is_refused_for_a_bad_host(client: TestClient) -> None:
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 400


# --- CSRF and CORS ------------------------------------------------------------------------------------


def test_a_change_without_the_token_is_403_and_changes_nothing(client: TestClient, staging: Staging) -> None:
    page_id = staging.stage(fetched(f"{BASE}/a", SECTIONED))
    response = client.post(f"{API}/pages/status", json={"ids": [page_id], "status": "approved"})
    assert response.status_code == 403
    assert client.post(f"{API}/jobs", json={"url": f"{BASE}/"}).status_code == 403
    page = staging.get_page(page_id)
    assert page is not None and page.status == "staged"


# The bytes case is a header with a non-ASCII character: it must be a 403, not a crash.
@pytest.mark.parametrize("sent", ["", "wrong", b"not-ascii-\xe9"])
def test_a_wrong_token_is_403(client: TestClient, sent: str | bytes) -> None:
    response = client.post(f"{API}/jobs", json={"url": f"{BASE}/"}, headers={TOKEN_HEADER: sent})
    assert response.status_code == 403


def test_a_foreign_origin_is_403_even_with_the_right_token(client: TestClient) -> None:
    token = token_of(client)
    for origin in ("https://evil.example", f"http://evil.example:{PORT}", "null", f"https://{HOST}"):
        response = client.post(f"{API}/jobs", json={"url": f"{BASE}/"}, headers={TOKEN_HEADER: token, "Origin": origin})
        assert response.status_code == 403, origin


@pytest.mark.parametrize("origin", [None, f"http://{HOST}"])
def test_own_origin_or_none_is_accepted_with_the_token(client: TestClient, origin: str | None) -> None:
    headers = {TOKEN_HEADER: token_of(client)}
    if origin:
        headers["Origin"] = origin
    assert client.post(f"{API}/jobs", json={"url": f"{BASE}/"}, headers=headers).status_code == 202


def test_localhost_origin_works_on_the_localhost_address(client: TestClient) -> None:
    headers = {TOKEN_HEADER: token_of(client), "Origin": f"http://localhost:{PORT}", "Host": f"localhost:{PORT}"}
    assert client.post(f"{API}/jobs", json={"url": f"{BASE}/"}, headers=headers).status_code == 202


def test_every_http_method_that_changes_things_needs_the_token(client: TestClient) -> None:
    for method in ("PUT", "PATCH", "DELETE", "OPTIONS"):
        assert client.request(method, f"{API}/pages/status").status_code == 403, method


def test_the_token_is_new_for_every_server_start(staging: Staging, site: Site, tmp_path: Path) -> None:
    first = token_of(build_client(staging, site, tmp_path))
    second = token_of(build_client(staging, site, tmp_path))
    assert first != second
    assert len(first) >= 32


def test_no_response_carries_a_cors_header(client: TestClient, staging: Staging) -> None:
    page_id = staging.stage(fetched(f"{BASE}/a", SECTIONED))
    token = token_of(client)
    foreign = {"Origin": "https://evil.example", "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": TOKEN_HEADER}
    responses = [
        client.get(f"{API}/session"),
        client.get(f"{API}/counts"),
        client.get(f"{API}/pages"),
        client.get(f"{API}/pages/{page_id}"),
        client.get(f"{API}/pages/{page_id}/original"),
        client.get(f"{API}/pages/999"),
        client.get(f"{API}/session", headers={"Origin": "https://evil.example"}),
        client.options(f"{API}/jobs", headers=foreign),  # the preflight a foreign page would send first
        client.post(f"{API}/jobs", json={"url": f"{BASE}/"}, headers={"Origin": "https://evil.example"}),
        client.post(f"{API}/pages/status", json={"ids": [page_id], "status": "approved"}, headers={TOKEN_HEADER: token}),
        client.get(f"{API}/counts", headers={"Host": "evil.example"}),
    ]
    assert len(responses) == 11
    for response in responses:
        cors = [name for name in response.headers if name.lower().startswith("access-control-")]
        assert cors == [], (response.request.url, cors)


# --- headers ------------------------------------------------------------------------------------------


def test_every_response_has_the_security_headers_and_the_app_csp(staging: Staging, site: Site, tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "picker.html").write_text("<!doctype html><title>picker</title>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("export {}", encoding="utf-8")
    client = build_client(staging, site, tmp_path)  # after the files exist: the assets folder is mounted at start
    token = token_of(client)
    responses = [
        client.get("/"),
        client.get("/assets/app.js"),
        client.get(f"{API}/counts"),
        client.get(f"{API}/pages/999"),  # an error
        client.get("/nothing-here"),  # no such route
        client.post(f"{API}/jobs", json={"url": "ftp://x"}, headers={TOKEN_HEADER: token}),  # a 422
        client.post(f"{API}/jobs", json={"url": f"{BASE}/"}),  # a 403
        client.get(f"{API}/counts", headers={"Host": "evil.example"}),  # a 400
    ]
    for response in responses:
        assert response.headers["x-content-type-options"] == "nosniff", response.request.url
        assert response.headers["referrer-policy"] == "no-referrer", response.request.url
        assert response.headers["content-security-policy"] in (APP_CSP, original_csp(PORT)), response.request.url


def test_app_csp_is_the_agreed_policy_and_the_page_gets_it(staging: Staging, site: Site, tmp_path: Path) -> None:
    assert APP_CSP == (
        "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
        "frame-ancestors 'none'; frame-src 'self'"
    )
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "picker.html").write_text("<!doctype html><title>picker</title>", encoding="utf-8")
    (dist / "index.html").write_text("<!doctype html><title>main app</title>", encoding="utf-8")
    page = build_client(staging, site, tmp_path).get("/")
    assert page.status_code == 200
    assert "picker" in page.text
    assert page.headers["content-security-policy"] == APP_CSP
    assert page.headers["cache-control"] == "no-cache"
    # The main app's page is not this server's to serve.
    assert build_client(staging, site, tmp_path).get("/index.html").status_code == 404


def test_the_page_says_how_to_build_when_it_is_missing(client: TestClient) -> None:
    response = client.get("/")
    assert response.status_code == 404
    assert "npm --prefix web run build" in response.text


# --- jobs ---------------------------------------------------------------------------------------------


def test_a_job_starts_with_202_and_reads_back_done_with_its_events(post: Callable[..., httpx.Response], client: TestClient) -> None:
    started = post("jobs", {"url": f"{BASE}/", "max_pages": 5, "max_depth": 2})
    assert started.status_code == 202
    job_id = started.json()["id"]

    job = client.get(f"{API}/jobs/{job_id}").json()
    assert job["status"] == "done"
    assert job["start_url"] == f"{BASE}/"
    assert (job["max_pages"], job["max_depth"]) == (5, 2)
    assert [(e["kind"], e["url"]) for e in job["events"]] == [("fetched", f"{BASE}/"), ("fetched", f"{BASE}/p2")]
    assert [p["title"] for p in client.get(f"{API}/pages", params={"job": job_id}).json()["pages"]] == ["First", "Second"]


def test_skipped_pages_show_their_reason(post: Callable[..., httpx.Response], client: TestClient, site: Site) -> None:
    site.routes["/"] = html("/p2", "/missing", title="First")
    job_id = post("jobs", {"url": f"{BASE}/"}).json()["id"]
    events = client.get(f"{API}/jobs/{job_id}").json()["events"]
    skipped = [e for e in events if e["kind"] == "skipped"]
    assert [e["url"] for e in skipped] == [f"{BASE}/missing"]
    assert skipped[0]["reason"]


def test_a_blocked_crawl_reads_back_as_blocked_with_its_reason(post: Callable[..., httpx.Response], client: TestClient, site: Site) -> None:
    site.routes["/p2"] = httpx.Response(403, text="no")
    job_id = post("jobs", {"url": f"{BASE}/"}).json()["id"]
    job = client.get(f"{API}/jobs/{job_id}").json()
    assert job["status"] == "blocked"
    assert "403" in job["message"]
    blocked = [e for e in job["events"] if e["kind"] == "blocked"]
    assert [e["url"] for e in blocked] == [f"{BASE}/p2"]
    assert "403" in blocked[0]["reason"]


def test_a_second_crawl_while_one_runs_is_409_and_works_after(client: TestClient, site: Site, post: Callable[..., httpx.Response]) -> None:
    site.hold = True  # the crawl does not run, so the first job stays "running"
    first = post("jobs", {"url": f"{BASE}/"})
    assert first.status_code == 202
    assert client.get(f"{API}/jobs/{first.json()['id']}").json()["status"] == "running"

    second = post("jobs", {"url": f"{BASE}/"})
    assert second.status_code == 409
    assert "already running" in second.json()["detail"]
    assert len(client.get(f"{API}/jobs").json()) == 1  # and no second job row was made

    site.hold = False
    site.run(*site.held[0])  # the first crawl finishes
    assert post("jobs", {"url": f"{BASE}/"}).status_code == 202


def test_a_job_left_running_by_a_dead_server_does_not_block_the_next_start(staging: Staging, site: Site, tmp_path: Path) -> None:
    dead = staging.create_job(f"{BASE}/", 5, 2)  # a crawl thread that died with its process
    client = build_client(staging, site, tmp_path)
    job = client.get(f"{API}/jobs/{dead}").json()
    assert job["status"] == "failed"
    assert "restarted" in job["message"]
    started = client.post(f"{API}/jobs", json={"url": f"{BASE}/"}, headers={TOKEN_HEADER: token_of(client)})
    assert started.status_code == 202


def test_a_start_that_fails_leaves_a_failed_job_not_a_running_one(staging: Staging, tmp_path: Path) -> None:
    def cannot_start(staging: Staging, request: CrawlRequest) -> None:
        raise RuntimeError("no threads left")

    client = TestClient(create_app(staging, start_job=cannot_start, port=PORT, web_dist=tmp_path), base_url=f"http://{HOST}")
    response = client.post(f"{API}/jobs", json={"url": f"{BASE}/"}, headers={TOKEN_HEADER: token_of(client)})
    assert response.status_code == 500
    assert staging.running_job_id() is None
    assert staging.recent_jobs()[0].status == "failed"


@pytest.mark.parametrize(
    "body",
    [
        {"url": f"{BASE}/", "max_pages": 0},
        {"url": f"{BASE}/", "max_pages": config.PICKER_MAX_PAGES_LIMIT + 1},
        {"url": f"{BASE}/", "max_depth": -1},
        {"url": f"{BASE}/", "max_depth": config.PICKER_MAX_DEPTH_LIMIT + 1},
        {"url": "ftp://example.com/"},
        {"url": "javascript:alert(1)"},
        {"url": "hello"},
        {"url": ""},
        {"url": "https://" + "a" * 3000},
        {},
    ],
)
def test_bad_job_bodies_are_422_and_make_no_job(post: Callable[..., httpx.Response], client: TestClient, body: dict[str, object]) -> None:
    assert post("jobs", body).status_code == 422
    assert client.get(f"{API}/jobs").json() == []


def test_limits_at_the_edge_are_accepted(post: Callable[..., httpx.Response]) -> None:
    body = {"url": f"{BASE}/", "max_pages": config.PICKER_MAX_PAGES_LIMIT, "max_depth": config.PICKER_MAX_DEPTH_LIMIT}
    assert post("jobs", body).status_code == 202


def test_unknown_job_is_404(client: TestClient) -> None:
    assert client.get(f"{API}/jobs/999").status_code == 404


# --- pages --------------------------------------------------------------------------------------------


@pytest.fixture
def three_pages(staging: Staging) -> list[int]:
    ids = [
        staging.stage(fetched(f"{BASE}/water", SECTIONED)),
        staging.stage(fetched(f"{BASE}/fire", SECTIONED.replace("Water", "Fire").replace("water", "wood"))),
        staging.stage(fetched(f"{BASE}/copy", SECTIONED)),  # the same text as /water
    ]
    staging.set_page_tags(ids, ["water"], "public-domain", [])  # approving needs tags since feature 5
    staging.set_page_status([ids[1]], "approved")
    return ids


def test_list_filters_by_status_search_and_duplicates(client: TestClient, three_pages: list[int]) -> None:
    def titles(**params: object) -> list[str]:
        response = client.get(f"{API}/pages", params=params)
        assert response.status_code == 200
        return [p["url"].rsplit("/", 1)[1] for p in response.json()["pages"]]

    assert titles() == ["water", "fire", "copy"]
    assert titles(status="approved") == ["fire"]
    assert titles(status="staged") == ["water", "copy"]
    assert titles(search="Fire") == ["fire"]
    assert titles(search="no such words anywhere") == []
    assert titles(duplicates_only="true") == ["copy"]
    assert titles(status="staged", search="water") == ["water", "copy"]


def test_list_rows_carry_the_duplicate_flags(client: TestClient, three_pages: list[int]) -> None:
    rows = {p["id"]: p for p in client.get(f"{API}/pages").json()["pages"]}
    assert rows[three_pages[2]]["duplicate_of"] == three_pages[0]
    assert rows[three_pages[0]]["duplicate_of"] is None
    assert set(rows[three_pages[0]]) >= {"id", "url", "title", "status", "near_duplicate_of", "near_duplicate_score"}


def test_list_pages_by_limit_and_offset_says_whether_more_exist(client: TestClient, three_pages: list[int]) -> None:
    first = client.get(f"{API}/pages", params={"limit": 2}).json()
    assert [p["id"] for p in first["pages"]] == three_pages[:2]
    assert first["has_more"] is True
    last = client.get(f"{API}/pages", params={"limit": 2, "offset": 2}).json()
    assert [p["id"] for p in last["pages"]] == three_pages[2:]
    assert last["has_more"] is False


@pytest.mark.parametrize("params", [{"status": "bogus"}, {"limit": 0}, {"limit": config.PICKER_PAGE_SIZE_MAX + 1}, {"offset": -1}, {"search": "x" * 201}])
def test_bad_list_parameters_are_422(client: TestClient, params: dict[str, object]) -> None:
    assert client.get(f"{API}/pages", params=params).status_code == 422


def test_a_search_with_sql_and_wildcards_is_just_text(client: TestClient, three_pages: list[int]) -> None:
    for text in ("'; DROP TABLE pages; --", "%", "_"):
        assert client.get(f"{API}/pages", params={"search": text}).json()["pages"] == []
    assert len(client.get(f"{API}/pages").json()["pages"]) == 3


def test_page_detail_has_sections_and_no_raw_headers(client: TestClient, three_pages: list[int]) -> None:
    detail = client.get(f"{API}/pages/{three_pages[0]}").json()
    assert detail["title"] == "Water"
    assert detail["markdown"].startswith("# Water")
    assert [s["heading"] for s in detail["sections"]] == [None, "Boiling", "Storing"]
    assert all(s["status"] == "staged" for s in detail["sections"])
    copy = client.get(f"{API}/pages/{three_pages[2]}").json()
    assert all(s["duplicate_of"] is not None for s in copy["sections"])  # the copy's sections repeat the first page's
    assert "headers" not in detail
    assert "raw_html" not in detail


def test_unknown_page_is_404_everywhere(client: TestClient, post: Callable[..., httpx.Response]) -> None:
    assert client.get(f"{API}/pages/999").status_code == 404
    assert client.get(f"{API}/pages/999/original").status_code == 404
    assert client.get(f"{API}/pages/abc").status_code == 422


# --- approving ----------------------------------------------------------------------------------------


def test_page_status_sets_the_page_and_all_its_sections(client: TestClient, post: Callable[..., httpx.Response], three_pages: list[int]) -> None:
    response = post("pages/status", {"ids": [three_pages[0], three_pages[2]], "status": "approved"})
    assert response.status_code == 200
    assert response.json() == {"staged": 0, "approved": 3, "rejected": 0}  # the new counts, so the page need not ask again
    detail = client.get(f"{API}/pages/{three_pages[0]}").json()
    assert detail["status"] == "approved"
    assert {s["status"] for s in detail["sections"]} == {"approved"}

    post("pages/status", {"ids": [three_pages[0]], "status": "rejected"})
    assert client.get(f"{API}/pages/{three_pages[0]}").json()["status"] == "rejected"
    post("pages/status", {"ids": [three_pages[0]], "status": "staged"})
    assert client.get(f"{API}/pages/{three_pages[0]}").json()["status"] == "staged"


def test_section_status_changes_only_those_sections(client: TestClient, post: Callable[..., httpx.Response], three_pages: list[int]) -> None:
    sections = client.get(f"{API}/pages/{three_pages[0]}").json()["sections"]
    assert post("sections/status", {"ids": [sections[1]["id"]], "status": "approved"}).status_code == 200
    detail = client.get(f"{API}/pages/{three_pages[0]}").json()
    assert [s["status"] for s in detail["sections"]] == ["staged", "approved", "staged"]
    assert detail["status"] == "staged"  # the page's own status is left alone
    other = client.get(f"{API}/pages/{three_pages[2]}").json()
    assert {s["status"] for s in other["sections"]} == {"staged"}  # and so is a page with the same text


@pytest.mark.parametrize("path", ["pages/status", "sections/status"])
@pytest.mark.parametrize(
    "body",
    [
        {"ids": [1], "status": "bogus"},
        {"ids": [1], "status": "STAGED"},
        {"ids": [1]},
        {"ids": [], "status": "approved"},
        {"ids": [0], "status": "approved"},
        {"ids": ["1; DROP TABLE pages"], "status": "approved"},
        {"ids": list(range(1, 1002)), "status": "approved"},
        {"status": "approved"},
    ],
)
def test_bad_status_bodies_are_422(post: Callable[..., httpx.Response], path: str, body: dict[str, object]) -> None:
    assert post(path, body).status_code == 422


def test_counts_endpoint_reports_every_status(client: TestClient, three_pages: list[int]) -> None:
    assert client.get(f"{API}/counts").json() == {"staged": 2, "approved": 1, "rejected": 0}


# --- tags ---------------------------------------------------------------------------------------------


@pytest.fixture
def untagged_pages(staging: Staging) -> list[int]:
    """Three pages on a host with no preset, so none has tags."""
    return [
        staging.stage(fetched(f"{BASE}/water", SECTIONED)),
        staging.stage(fetched(f"{BASE}/fire", SECTIONED.replace("Water", "Fire").replace("water", "wood"))),
        staging.stage(fetched(f"{BASE}/rope", SECTIONED.replace("Water", "Rope").replace("water", "cord"))),
    ]


def test_vocab_returns_all_three_lists_with_labels_and_descriptions(client: TestClient) -> None:
    vocab = client.get(f"{API}/vocab").json()
    assert [t["id"] for t in vocab["topics"]] == list(tags.TOPIC_IDS)
    assert {"id": "first-aid", "label": "First aid", "description": ""} in vocab["topics"]
    assert [lic["id"] for lic in vocab["licenses"]] == ["public-domain", "cc-by", "cc-by-sa", "non-commercial", "unknown"]
    assert [s["id"] for s in vocab["safety_tags"]] == ["medical-verify", "never-eat", "historical", "community-advice"]
    assert all(s["description"] for s in vocab["safety_tags"])  # the page shows a line next to each


def test_the_tags_endpoint_sets_tags_on_many_pages_at_once(
    client: TestClient, post: Callable[..., httpx.Response], untagged_pages: list[int]
) -> None:
    body = {"ids": untagged_pages[:2], "topics": ["fire", "water"], "license": "cc-by-sa", "safety_tags": ["never-eat"]}
    assert post("pages/tags", body).status_code == 200
    for page_id in untagged_pages[:2]:
        detail = client.get(f"{API}/pages/{page_id}").json()
        assert (detail["topics"], detail["license"], detail["safety_tags"]) == (["water", "fire"], "cc-by-sa", ["never-eat"])
        assert detail["tags_from_preset"] is False
    other = client.get(f"{API}/pages/{untagged_pages[2]}").json()
    assert (other["topics"], other["license"], other["safety_tags"]) == ([], None, [])


@pytest.mark.parametrize(
    "body",
    [
        {"ids": [1], "topics": ["wter"], "license": "cc-by", "safety_tags": []},
        {"ids": [1], "topics": ["water"], "license": "gpl", "safety_tags": []},
        {"ids": [1], "topics": ["water"], "license": "cc-by", "safety_tags": ["safe"]},
        {"ids": [1], "topics": "water", "license": "cc-by", "safety_tags": []},
        {"ids": [], "topics": ["water"], "license": "cc-by", "safety_tags": []},
        {"ids": [0], "topics": ["water"], "license": "cc-by", "safety_tags": []},
        {"topics": ["water"], "license": "cc-by", "safety_tags": []},
        {"ids": [1], "topics": ["water"], "safety_tags": []},
    ],
)
def test_bad_tag_bodies_are_422_and_change_nothing(
    client: TestClient, post: Callable[..., httpx.Response], untagged_pages: list[int], body: dict[str, object]
) -> None:
    assert post("pages/tags", body).status_code == 422
    assert client.get(f"{API}/pages/{untagged_pages[0]}").json()["topics"] == []


def test_the_422_for_a_bad_topic_says_which_word_and_what_is_allowed(post: Callable[..., httpx.Response], untagged_pages: list[int]) -> None:
    response = post("pages/tags", {"ids": untagged_pages, "topics": ["wter"], "license": "cc-by", "safety_tags": []})
    assert response.status_code == 422
    assert "wter" in response.text and "Choose from" in response.text


def test_tag_changes_need_the_token_and_the_host(client: TestClient, untagged_pages: list[int]) -> None:
    body = {"ids": untagged_pages, "topics": ["water"], "license": "cc-by", "safety_tags": []}
    assert client.post(f"{API}/pages/tags", json=body).status_code == 403
    bad_origin = {TOKEN_HEADER: token_of(client), "Origin": "https://evil.example"}
    assert client.post(f"{API}/pages/tags", json=body, headers=bad_origin).status_code == 403
    assert client.post(f"{API}/pages/tags", json=body, headers={"Host": "evil.example"}).status_code == 400
    assert client.get(f"{API}/vocab", headers={"Host": "evil.example"}).status_code == 400
    assert client.get(f"{API}/pages/{untagged_pages[0]}").json()["topics"] == []


def test_a_refused_approval_is_409_with_the_untagged_ids_and_changes_nothing(
    client: TestClient, post: Callable[..., httpx.Response], staging: Staging, untagged_pages: list[int]
) -> None:
    staging.set_page_tags(untagged_pages[:1], ["water"], "cc-by", [])  # one page is fine, the other two are not

    response = post("pages/status", {"ids": untagged_pages, "status": "approved"})
    assert response.status_code == 409
    body = response.json()
    assert body["reason"] == "untagged"
    assert body["untagged_page_ids"] == untagged_pages[1:]
    assert body["unknown_license_page_ids"] == []
    assert f"#{untagged_pages[1]}" in body["detail"]
    assert client.get(f"{API}/counts").json() == {"staged": 3, "approved": 0, "rejected": 0}  # not even the tagged one
    assert response.headers["x-content-type-options"] == "nosniff"  # the guards still wrap a 409

    section_id = client.get(f"{API}/pages/{untagged_pages[1]}").json()["sections"][0]["id"]
    refused = post("sections/status", {"ids": [section_id], "status": "approved"})
    assert refused.status_code == 409 and refused.json()["untagged_page_ids"] == [untagged_pages[1]]


def test_unknown_license_is_409_until_the_confirm_is_sent(
    client: TestClient, post: Callable[..., httpx.Response], untagged_pages: list[int]
) -> None:
    page_id = untagged_pages[0]
    post("pages/tags", {"ids": [page_id], "topics": ["water"], "license": "unknown", "safety_tags": []})

    refused = post("pages/status", {"ids": [page_id], "status": "approved"})
    assert refused.status_code == 409
    assert refused.json()["reason"] == "unknown_license"
    assert refused.json()["unknown_license_page_ids"] == [page_id]
    assert "unknown" in refused.json()["detail"]
    assert post("pages/status", {"ids": [page_id], "status": "approved", "confirm_unknown_license": False}).status_code == 409
    assert client.get(f"{API}/counts").json()["approved"] == 0

    allowed = post("pages/status", {"ids": [page_id], "status": "approved", "confirm_unknown_license": True})
    assert allowed.status_code == 200
    assert allowed.json() == {"staged": 2, "approved": 1, "rejected": 0}

    post("pages/status", {"ids": [page_id], "status": "staged"})
    section_id = client.get(f"{API}/pages/{page_id}").json()["sections"][1]["id"]
    assert post("sections/status", {"ids": [section_id], "status": "approved"}).status_code == 409
    assert post("sections/status", {"ids": [section_id], "status": "approved", "confirm_unknown_license": True}).status_code == 200


def test_reject_and_back_to_staged_work_on_untagged_pages_over_http(
    client: TestClient, post: Callable[..., httpx.Response], untagged_pages: list[int]
) -> None:
    assert post("pages/status", {"ids": untagged_pages, "status": "rejected"}).json()["rejected"] == 3
    assert post("pages/status", {"ids": untagged_pages, "status": "staged"}).json()["staged"] == 3


def test_the_confirm_must_be_a_boolean(post: Callable[..., httpx.Response], untagged_pages: list[int]) -> None:
    body = {"ids": untagged_pages, "status": "approved", "confirm_unknown_license": "perhaps"}
    assert post("pages/status", body).status_code == 422


def test_list_rows_and_detail_carry_the_tags_and_where_they_came_from(
    client: TestClient, staging: Staging, untagged_pages: list[int]
) -> None:
    ready = staging.stage(fetched("https://www.ready.gov/drought", (FIXTURES / "ready_gov_drought.html").read_text(encoding="utf-8")))
    rows = {p["id"]: p for p in client.get(f"{API}/pages").json()["pages"]}
    assert (rows[ready]["topics"], rows[ready]["license"], rows[ready]["safety_tags"]) == (["disaster-prep"], "public-domain", [])
    assert rows[ready]["tags_from_preset"] is True
    assert (rows[untagged_pages[0]]["topics"], rows[untagged_pages[0]]["license"]) == ([], None)
    assert rows[untagged_pages[0]]["tags_from_preset"] is False
    assert client.get(f"{API}/pages/{ready}").json()["tags_from_preset"] is True


def test_list_filters_by_topic_license_and_untagged(
    client: TestClient, post: Callable[..., httpx.Response], untagged_pages: list[int]
) -> None:
    water, fire, rope = untagged_pages
    post("pages/tags", {"ids": [water], "topics": ["water", "food"], "license": "cc-by", "safety_tags": []})
    post("pages/tags", {"ids": [fire], "topics": ["fire"], "license": "unknown", "safety_tags": []})

    def ids(**params: object) -> list[int]:
        response = client.get(f"{API}/pages", params=params)
        assert response.status_code == 200
        return [p["id"] for p in response.json()["pages"]]

    assert ids(topic="food") == [water]
    assert ids(topic="fire") == [fire]
    assert ids(license="unknown") == [fire]
    assert ids(license="cc-by") == [water]
    assert ids(untagged="true") == [rope]
    assert ids(untagged="false") == untagged_pages
    assert ids(topic="water", license="unknown") == []  # filters combine


@pytest.mark.parametrize("params", [{"topic": "wter"}, {"license": "gpl"}, {"untagged": "maybe"}])
def test_a_word_outside_the_vocabulary_in_a_filter_is_422(client: TestClient, params: dict[str, object]) -> None:
    assert client.get(f"{API}/pages", params=params).status_code == 422


def test_the_repro_clearing_tags_after_approval_ends_staged_and_the_reply_says_so(
    client: TestClient, post: Callable[..., httpx.Response], untagged_pages: list[int]
) -> None:
    page_id = untagged_pages[0]
    post("pages/tags", {"ids": [page_id], "topics": ["water"], "license": "unknown", "safety_tags": []})
    assert post("pages/status", {"ids": [page_id], "status": "approved", "confirm_unknown_license": True}).status_code == 200

    response = post("pages/tags", {"ids": [page_id], "topics": [], "license": None, "safety_tags": []})

    assert response.status_code == 200
    assert response.json() == {"counts": {"staged": 3, "approved": 0, "rejected": 0}, "unapproved_page_ids": [page_id]}
    detail = client.get(f"{API}/pages/{page_id}").json()
    assert detail["status"] == "staged" and {s["status"] for s in detail["sections"]} == {"staged"}


def test_tagging_that_keeps_approvals_reports_no_unapproved_pages(
    client: TestClient, post: Callable[..., httpx.Response], untagged_pages: list[int]
) -> None:
    page_id = untagged_pages[0]
    post("pages/tags", {"ids": [page_id], "topics": ["water"], "license": "public-domain", "safety_tags": []})
    post("pages/status", {"ids": [page_id], "status": "approved"})

    response = post("pages/tags", {"ids": untagged_pages, "topics": ["water"], "license": "cc-by", "safety_tags": []})

    assert response.json()["unapproved_page_ids"] == []
    assert response.json()["counts"] == {"staged": 2, "approved": 1, "rejected": 0}


# --- the original page --------------------------------------------------------------------------------


def test_original_is_the_stored_page_made_safe_and_sandboxed(client: TestClient, staging: Staging) -> None:
    hostile = (FIXTURES / "hostile_page.html").read_text(encoding="utf-8").replace(
        "<head>",
        '<head><meta http-equiv="refresh" content="0;url=https://evil.example/home">'
        '<base href="https://evil.example/"><link rel="stylesheet" href="https://evil.example/a.css">',
    ) + '<a href="#top">jump</a><img src="data:image/png;base64,AAAA"><img src="https://evil.example/pixel.png" srcset="https://evil.example/p.png 2x">'
    page_id = staging.stage(fetched("https://www.example.com/hostile", hostile))

    response = client.get(f"{API}/pages/{page_id}/original")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    csp = response.headers["content-security-policy"]
    assert csp == original_csp(PORT)
    assert csp.startswith("sandbox;")
    # Both ancestors are named. 'self' must not come back: with `sandbox` the document has an opaque
    # origin, 'self' matches no ancestor, and the browser refuses to draw the frame (a blank view).
    # TestClient cannot render a frame, so this only pins the header; the frame needs a real browser.
    assert f"frame-ancestors http://127.0.0.1:{PORT} http://localhost:{PORT}" in csp
    assert "'self'" not in csp
    assert response.headers["x-content-type-options"] == "nosniff"

    body = response.text.lower()
    for gone in (
        "<script", "alert(", "refresh", "<base", "<link", "<iframe", "<object", "<embed",
        "onload", "onclick", "onerror", "javascript:", "vbscript:", "evil.example", "srcset",
        "https://example.org", "data:text/html", 'action="/steal"',
    ):  # fmt: skip
        assert gone not in body, gone
    # What the reader came to see is still there, and so are the links that stay on the page.
    assert "water storage notes" in body
    assert "keep water in food-grade containers" in body
    assert 'href="#top"' in body
    assert 'src="data:image/png;base64,aaaa"' in body


def test_original_serves_the_stored_copy_and_never_asks_the_site(client: TestClient, staging: Staging, site: Site) -> None:
    page_id = staging.stage(fetched(f"{BASE}/stored", SECTIONED))
    site.routes["/stored"] = httpx.Response(200, text="LIVE VERSION")
    response = client.get(f"{API}/pages/{page_id}/original")
    assert "Boil it for one full minute" in response.text
    assert "LIVE VERSION" not in response.text


# --- the front end is not allowed to render page text as HTML -------------------------------------------


def test_the_web_source_never_renders_scraped_text_as_html() -> None:
    src = Path(__file__).parent.parent / "web" / "src"
    files = [f for f in src.rglob("*") if f.suffix in {".ts", ".tsx", ".html", ".js", ".jsx"}]
    assert any(f.name == "PickerApp.tsx" for f in files), "the picker front end is not where the test looks"
    # allow-scripts: next to the frame's allow-same-origin it would let the stored page remove its own sandbox.
    for forbidden in ("dangerouslySetInnerHTML", "rehype-raw", "innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "allow-scripts"):
        found = [str(f.relative_to(src)) for f in files if forbidden in f.read_text(encoding="utf-8")]
        assert found == [], f"{forbidden} in {found}"
    package = (src.parent / "package.json").read_text(encoding="utf-8")
    assert "rehype-raw" not in package


def test_the_page_has_no_outside_address() -> None:
    web = Path(__file__).parent.parent / "web"
    page = (web / "picker.html").read_text(encoding="utf-8")
    assert "http://" not in page and "https://" not in page
    iframe_source = (web / "src" / "picker" / "Preview.tsx").read_text(encoding="utf-8")
    # Exactly this flag: sandbox="" had its request refused in the Chromium we tested, and anything more (forms,
    # popups, scripts) is not needed. The sealed document comes from the response header, tested below.
    assert 'sandbox="allow-same-origin"' in iframe_source
    assert iframe_source.count("sandbox=") == 1


def test_the_original_header_keeps_the_document_sealed() -> None:
    # The iframe tag allows same-origin, so this header is the layer that keeps the document opaque and
    # script-free. A flag added here would open it up.
    csp = original_csp(PORT)
    assert csp.startswith("sandbox;")
    assert "allow-" not in csp
    directives = [part.strip().split(" ")[0] for part in csp.split(";")]
    assert directives.count("sandbox") == 1


# --- `rag picker` -------------------------------------------------------------------------------------


def test_rag_picker_binds_only_to_loopback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import uvicorn

    monkeypatch.setattr(config, "PICKER_STAGING_DIR", tmp_path / "staging")
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))
    monkeypatch.setattr(sys, "argv", ["rag", "picker"])
    cli.main()
    assert calls == [{"host": "127.0.0.1", "port": config.PICKER_PORT}]

    calls.clear()
    monkeypatch.setattr(sys, "argv", ["rag", "picker", "--port", "9123"])
    cli.main()
    assert calls == [{"host": "127.0.0.1", "port": 9123}]
    assert config.PICKER_PORT != 8000  # 8000 is `rag serve`


def test_the_app_built_by_rag_picker_checks_the_port_it_was_given(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import uvicorn

    monkeypatch.setattr(config, "PICKER_STAGING_DIR", tmp_path / "staging")
    apps: list[object] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: apps.append(app))
    monkeypatch.setattr(sys, "argv", ["rag", "picker", "--port", "9123"])
    cli.main()
    client = TestClient(apps[0], base_url="http://127.0.0.1:9123")  # type: ignore[arg-type]
    assert client.get(f"{API}/counts").status_code == 200
    assert client.get(f"{API}/counts", headers={"Host": "127.0.0.1:8001"}).status_code == 400


def test_staging_helpers_the_server_relies_on(staging: Staging) -> None:
    assert staging.running_job_id() is None
    job_id = staging.create_job(f"{BASE}/", 5, 2)
    assert staging.running_job_id() == job_id
    assert staging.fail_running_jobs("stopped") == 1
    assert staging.running_job_id() is None
    page_id = staging.stage(fetched(f"{BASE}/a", SECTIONED))
    assert staging.raw_html(page_id) == SECTIONED
    assert staging.raw_html(999) is None
    assert [j.id for j in staging.recent_jobs()] == [job_id]
    assert server.LOCAL_HOST == "127.0.0.1"


# --- export -------------------------------------------------------------------------------------------


@pytest.fixture
def corpus_dir(tmp_path: Path) -> Path:
    return tmp_path / "corpus"  # not created: a dry run and an empty export must leave it that way


@pytest.fixture
def export_client(staging: Staging, site: Site, tmp_path: Path, corpus_dir: Path) -> TestClient:
    return TestClient(
        create_app(staging, start_job=site.start, port=PORT, web_dist=tmp_path / "dist", corpus_dir=corpus_dir),
        base_url=f"http://{HOST}",
    )


def approve_a_page(staging: Staging) -> int:
    page_id = staging.stage(fetched(f"{BASE}/water", SECTIONED))
    staging.set_page_tags([page_id], ["water"], "public-domain", [])
    staging.set_page_status([page_id], "approved")
    return page_id


def test_export_needs_the_token_and_the_right_origin(export_client: TestClient, staging: Staging, corpus_dir: Path) -> None:
    approve_a_page(staging)
    body = {"per": "page", "write_index": True, "dry_run": False}
    assert export_client.post(f"{API}/export", json=body).status_code == 403
    bad_origin = {TOKEN_HEADER: token_of(export_client), "Origin": "https://evil.example"}
    assert export_client.post(f"{API}/export", json=body, headers=bad_origin).status_code == 403
    assert export_client.post(f"{API}/export", json=body, headers={"Host": "evil.example"}).status_code == 400
    assert not corpus_dir.exists()


def test_export_writes_the_approved_pages_and_returns_the_report(
    export_client: TestClient, staging: Staging, corpus_dir: Path
) -> None:
    approve_a_page(staging)
    token = {TOKEN_HEADER: token_of(export_client)}

    response = export_client.post(f"{API}/export", json={"per": "section"}, headers=token)

    assert response.status_code == 200
    report = response.json()
    assert report["corpus_dir"] == str(corpus_dir) and report["per"] == "section" and report["dry_run"] is False
    assert [item["path"].split("/")[-1].split("--")[-1] for item in report["written"]] == [
        "0-intro.md", "1-boiling.md", "2-storing.md", "index.jsonl",
    ]  # fmt: skip
    assert all(item["reason"] for item in report["written"])
    assert len(list(corpus_dir.rglob("*.md"))) == 3
    again = export_client.post(f"{API}/export", json={"per": "section"}, headers=token).json()
    assert again["written"] == [] and len(again["unchanged"]) == 4


def test_a_dry_run_over_http_writes_nothing_and_says_what_it_would_do(
    export_client: TestClient, staging: Staging, corpus_dir: Path
) -> None:
    approve_a_page(staging)
    response = export_client.post(
        f"{API}/export", json={"dry_run": True}, headers={TOKEN_HEADER: token_of(export_client)}
    )
    assert response.status_code == 200
    assert response.json()["dry_run"] is True and len(response.json()["written"]) == 2
    assert not corpus_dir.exists()


def test_export_says_where_it_writes_and_refuses_a_made_up_mode(export_client: TestClient, corpus_dir: Path) -> None:
    assert export_client.get(f"{API}/export").json() == {"corpus_dir": str(corpus_dir)}
    token = {TOKEN_HEADER: token_of(export_client)}
    assert export_client.post(f"{API}/export", json={"per": "chapter"}, headers=token).status_code == 422
    assert export_client.post(f"{API}/export", json={"dry_run": "maybe"}, headers=token).status_code == 422


def test_a_manifest_that_cannot_be_read_is_a_500_that_says_nothing_was_written(
    export_client: TestClient, staging: Staging, corpus_dir: Path
) -> None:
    approve_a_page(staging)
    corpus_dir.mkdir()
    (corpus_dir / ".picker-manifest.json").write_text("{broken")
    response = export_client.post(f"{API}/export", json={}, headers={TOKEN_HEADER: token_of(export_client)})
    assert response.status_code == 500 and "before writing anything" in response.json()["detail"]
    assert [p.name for p in corpus_dir.iterdir()] == [".picker-manifest.json"]
