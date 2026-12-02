from pathlib import Path

import httpx
import pytest

from picker_fakes import html, make
from survival_rag.picker.fetch import MemoryCache
from survival_rag.picker.robots import RobotsUnavailable, policy_from_response

ROBOTS = (Path(__file__).parent / "fixtures" / "ready_gov_robots.txt").read_text(encoding="utf-8")
TOKEN = "survival-rag"
FIVE_PAGES = {"/": html("/p2", "/p3", "/p4", "/p5"), **{f"/p{n}": html() for n in range(2, 6)}}
HTML_HEADERS = {"content-type": "text/html"}


def robots(text: str) -> httpx.Response:
    return httpx.Response(200, text=text, headers={"content-type": "text/plain"})


# --- robots.txt ---------------------------------------------------------------------------------


def test_ready_gov_robots_wildcards_are_understood():
    policy = policy_from_response(200, ROBOTS, TOKEN)
    base = "https://www.ready.gov"
    assert policy.allows(f"{base}/drought")
    assert not policy.allows(f"{base}/search/x")
    assert not policy.allows(f"{base}/search?q=a")
    assert not policy.allows(f"{base}/foo/media/oembed")  # needs `*` support


def test_missing_robots_allows_all_and_refused_robots_denies_all():
    assert policy_from_response(404, "", TOKEN).allows("https://x.example/anything")
    assert not policy_from_response(403, "", TOKEN).allows("https://x.example/anything")
    assert not policy_from_response(401, "", TOKEN).allows("https://x.example/anything")


def test_robots_server_error_is_not_read_as_permission():
    with pytest.raises(RobotsUnavailable):
        policy_from_response(500, "", TOKEN)


def test_crawl_skips_a_page_robots_disallows():
    routes = {"/robots.txt": robots(ROBOTS), "/": html("/search?q=a", "/ok", "/x/media/oembed"), "/ok": html()}
    fetcher, site, _ = make(routes)
    result = fetcher.crawl("https://www.example.com/")
    assert site.paths() == ["/", "/ok"]
    assert sorted(s.url for s in result.skipped) == [
        "https://www.example.com/search?q=a",
        "https://www.example.com/x/media/oembed",
    ]


def test_robots_is_fetched_once_per_host():
    fetcher, site, _ = make(FIVE_PAGES)
    fetcher.crawl("https://www.example.com/")
    assert site.paths(include_robots=True).count("/robots.txt") == 1


def test_robots_403_means_the_whole_site_is_off_limits():
    fetcher, site, _ = make({"/robots.txt": httpx.Response(403), **FIVE_PAGES})
    result = fetcher.crawl("https://www.example.com/")
    assert site.paths() == []
    assert result.pages == [] and not result.blocked
    assert result.skipped[0].reason == "disallowed by robots.txt"


def test_robots_server_error_stops_the_crawl_with_a_message():
    fetcher, site, _ = make({"/robots.txt": httpx.Response(501), **FIVE_PAGES})
    result = fetcher.crawl("https://www.example.com/")
    assert site.paths() == []
    assert "robots.txt" in result.blocked[0].reason


def test_crawl_delay_above_two_seconds_is_honoured():
    routes = {"/robots.txt": robots("User-agent: *\nCrawl-delay: 10\n"), "/": html("/a"), "/a": html()}
    fetcher, site, _ = make(routes)
    fetcher.crawl("https://www.example.com/")
    page_times = [r.at for r in site.requests if r.path != "/robots.txt"]
    assert page_times[1] - page_times[0] >= 10


# --- blocks -------------------------------------------------------------------------------------

CHALLENGES = {
    "403": httpx.Response(403, text="forbidden"),
    "429": httpx.Response(429, text="slow down", headers={"retry-after": "60"}),
    "503": httpx.Response(503, text="unavailable"),
    "cf-mitigated": httpx.Response(200, text="x", headers={"cf-mitigated": "challenge", **HTML_HEADERS}),
    "cloudflare-title": html(title="Just a moment...", filler=900),
    "cloudflare-script": httpx.Response(
        200, text="<html><title>Hi</title><script>window._cf_chl_opt={}</script>" + "x" * 600, headers=HTML_HEADERS
    ),
    "akamai": httpx.Response(
        200,
        text="<html><title>Access Denied</title><body>" + "No permission. " * 40 + "Reference #18.1a2b</body></html>",
        headers=HTML_HEADERS,
    ),
    "captcha": html(title="Please solve this CAPTCHA", filler=900),
    "tiny-html": httpx.Response(200, text="<html><body>ok</body></html>", headers=HTML_HEADERS),
}


@pytest.mark.parametrize("kind", CHALLENGES)
def test_a_block_on_page_two_stops_the_whole_crawl(kind: str):
    fetcher, site, _ = make({**FIVE_PAGES, "/p2": CHALLENGES[kind]})
    result = fetcher.crawl("https://www.example.com/")
    assert site.paths() == ["/", "/p2"]  # pages 3 to 5 were never requested, and p2 was not retried
    assert [p.final_url for p in result.pages] == ["https://www.example.com/"]
    assert len(result.blocked) == 1
    assert result.blocked[0].url == "https://www.example.com/p2"
    assert result.blocked[0].reason


def test_blocked_result_carries_status_and_reason():
    fetcher, _, _ = make({**FIVE_PAGES, "/p2": CHALLENGES["429"]})
    blocked = fetcher.crawl("https://www.example.com/").blocked[0]
    assert blocked.status == 429
    assert "429" in blocked.reason


def test_a_normal_404_is_skipped_not_a_block():
    fetcher, site, _ = make({**FIVE_PAGES, "/p2": httpx.Response(404)})
    result = fetcher.crawl("https://www.example.com/")
    assert not result.blocked
    assert site.paths() == ["/", "/p2", "/p3", "/p4", "/p5"]
    assert result.skipped[0].reason == "HTTP 404"


# --- politeness and retries ---------------------------------------------------------------------


def test_requests_to_one_host_are_one_to_two_seconds_apart():
    fetcher, site, _ = make(FIVE_PAGES)
    fetcher.crawl("https://www.example.com/")
    times = [r.at for r in site.requests]
    assert len(times) == 6  # robots.txt plus five pages
    gaps = [later - earlier for earlier, later in zip(times, times[1:])]
    assert all(1.0 <= gap <= 2.0 for gap in gaps)


def test_a_500_is_retried_after_5_seconds_and_then_succeeds():
    replies = iter([httpx.Response(500), html()])
    fetcher, site, clock = make({"/": lambda request: next(replies)})
    result = fetcher.fetch_one("https://www.example.com/")
    assert len(result.pages) == 1
    assert site.paths() == ["/", "/"]
    assert 5.0 in clock.sleeps


def test_retries_stop_after_two_with_backoff_5_then_15():
    fetcher, site, clock = make({"/": httpx.Response(502)})
    result = fetcher.fetch_one("https://www.example.com/")
    assert site.paths() == ["/", "/", "/"]
    assert [s for s in clock.sleeps if s >= 5] == [5.0, 15.0]
    assert result.skipped[0].reason == "HTTP 502"


def test_connection_errors_are_retried():
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    fetcher, site, _ = make({"/": refuse})
    result = fetcher.fetch_one("https://www.example.com/")
    assert site.paths() == ["/", "/", "/"]
    assert result.skipped[0].reason.startswith("connection failed")


def test_other_errors_are_not_retried():
    fetcher, site, _ = make({"/": httpx.Response(404)})
    fetcher.fetch_one("https://www.example.com/")
    assert site.paths() == ["/"]


# --- cache --------------------------------------------------------------------------------------


def test_the_same_url_crawled_twice_is_requested_once():
    fetcher, site, _ = make({"/": html()})
    first = fetcher.fetch_one("https://www.example.com/")
    second = fetcher.fetch_one("https://www.example.com/#again")
    assert site.paths() == ["/"]
    assert first.pages == second.pages


def test_a_cache_shared_with_a_new_fetcher_still_prevents_the_request():
    cache = MemoryCache()
    make({"/": html()}, cache=cache)[0].fetch_one("https://www.example.com/")
    fetcher, site, _ = make({"/": html()}, cache=cache)
    assert len(fetcher.fetch_one("https://www.example.com/").pages) == 1
    assert site.requests == []


# --- crawl shape --------------------------------------------------------------------------------


def test_only_the_same_host_is_followed():
    links = ["https://www.example.com/a", "https://other.example.com/b", "https://example.com/c", "/d"]
    fetcher, site, _ = make({"/": html(*links), "/a": html(), "/d": html()})
    fetcher.crawl("https://www.example.com/")
    assert {r.host for r in site.requests} == {"www.example.com"}
    assert site.paths() == ["/", "/a", "/d"]


def test_the_same_page_is_not_queued_twice():
    routes = {"/": html("/a", "/a#top", "HTTPS://WWW.EXAMPLE.COM/a", "/b"), "/a": html("/b", "/"), "/b": html("/a")}
    fetcher, site, _ = make(routes)
    fetcher.crawl("https://www.example.com/")
    assert site.paths() == ["/", "/a", "/b"]


def test_crawl_is_breadth_first_and_respects_depth_and_page_limits():
    routes = {
        "/": html("/a", "/b"),
        "/a": html("/a1"),
        "/b": html("/b1"),
        "/a1": html("/a2"),
        "/b1": html(),
        "/a2": html(),
    }
    fetcher, site, _ = make(routes)
    fetcher.crawl("https://www.example.com/", max_depth=2)
    assert site.paths() == ["/", "/a", "/b", "/a1", "/b1"]  # /a2 is depth 3
    fetcher, site, _ = make(routes)
    assert len(fetcher.crawl("https://www.example.com/", max_pages=3).pages) == 3
    assert site.paths() == ["/", "/a", "/b"]


def test_non_html_is_skipped_and_its_links_are_not_followed():
    pdf = httpx.Response(200, content=b"%PDF-1.4 /a", headers={"content-type": "application/pdf"})
    fetcher, _, _ = make({"/": html("/doc.pdf"), "/doc.pdf": pdf})
    result = fetcher.crawl("https://www.example.com/")
    assert result.skipped[0].reason == "not HTML (application/pdf)"
    assert len(result.pages) == 1


def test_a_body_over_5_mb_is_skipped():
    big = httpx.Response(200, content=b"<html>" + b"x" * (5 * 1024 * 1024), headers=HTML_HEADERS)
    fetcher, _, _ = make({"/": big})
    result = fetcher.fetch_one("https://www.example.com/")
    assert result.pages == []
    assert "limit" in result.skipped[0].reason


def test_links_with_other_schemes_or_user_info_are_ignored():
    links = ["mailto:a@b.c", "javascript:void(0)", "https://u:p@www.example.com/x", "/ok"]
    fetcher, site, _ = make({"/": html(*links), "/ok": html()})
    fetcher.crawl("https://www.example.com/")
    assert site.paths() == ["/", "/ok"]


def test_same_host_redirects_are_followed_and_other_hosts_are_not():
    routes = {
        "/": httpx.Response(301, headers={"location": "/home"}),
        "/home": html(),
        "/away": httpx.Response(302, headers={"location": "https://evil.example.net/"}),
    }
    page = make(routes)[0].fetch_one("https://www.example.com/").pages[0]
    assert (page.url, page.final_url) == ("https://www.example.com/", "https://www.example.com/home")
    result = make(routes)[0].fetch_one("https://www.example.com/away")
    assert result.pages == []
    assert "another host" in result.skipped[0].reason


def test_a_redirect_loop_gives_up_after_five_hops():
    fetcher, site, _ = make({"/": httpx.Response(302, headers={"location": "/"})})
    result = fetcher.fetch_one("https://www.example.com/")
    assert "redirects" in result.skipped[0].reason
    assert site.paths().count("/") == 6  # the first request plus five hops


def test_page_record_has_what_staging_needs():
    fetcher, _, _ = make({"/": html("/a", title="Hello")})
    page = fetcher.fetch_one("https://www.example.com/").pages[0]
    assert page.status == 200
    assert page.content_type == "text/html; charset=utf-8"
    assert "<title>Hello</title>" in page.html
    assert page.size == len(page.html.encode())
    assert page.fetched_at.utcoffset().total_seconds() == 0


def test_user_agent_is_ours_and_has_no_personal_details():
    seen: list[str] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["user-agent"])
        return html()

    make({"/": record})[0].fetch_one("https://www.example.com/")
    assert seen == ["survival-rag (personal offline archive)"]


def test_progress_callback_sees_each_result_in_order():
    fetcher, _, _ = make({"/": html("/missing"), "/missing": httpx.Response(404)})
    events: list[object] = []
    fetcher.crawl("https://www.example.com/", progress=events.append)
    assert [type(e).__name__ for e in events] == ["FetchedPage", "Skipped"]


def test_a_failed_address_falls_back_to_the_next_checked_one():
    # IPv6 first, as a PC with no IPv6 route would see it fail to connect.
    def connect(request: httpx.Request) -> httpx.Response:
        if request.url.host == "2606:4700:4700::1111":
            raise httpx.ConnectError("no route")
        return html()

    fetcher, site, clock = make({"/": connect}, resolver=lambda host, port: ["2606:4700:4700::1111", "93.184.216.34"])
    result = fetcher.fetch_one("https://www.example.com/")
    assert len(result.pages) == 1
    assert [r.connected_to for r in site.requests if r.path == "/"] == ["2606:4700:4700::1111", "93.184.216.34"]
    assert not any(s >= 5 for s in clock.sleeps)  # moving to the next address is not a retry
