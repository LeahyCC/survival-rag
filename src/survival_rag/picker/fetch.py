"""Fetch one page or crawl a site, politely and safely.

Order of events for every request:

  URL -> guard (public address only) -> robots.txt allows? -> wait our turn -> request
      -> status check -> block check -> same-host links queued

The one rule that matters most: if the site says no (403, 429, 503, a challenge page), the whole
crawl stops. We never retry, change the User-Agent or try another way in. Pages are untrusted data:
they are parsed for links and stored as text, never run and never given to a model.
"""

import random
import re
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Protocol
from urllib.parse import urljoin, urlsplit

import httpx

from survival_rag import config
from survival_rag.picker.guard import (
    CheckedUrl,
    Resolver,
    UnsafeUrlError,
    check_url,
    normalize_url,
    system_resolver,
)
from survival_rag.picker.robots import RobotsPolicy, RobotsUnavailable, policy_from_response

_REDIRECT_STATUSES = (301, 302, 303, 307, 308)
_HTML_TYPES = ("text/html", "application/xhtml+xml")
# Response headers worth keeping for later cards (freshness checks, language). Lowercase names.
_KEPT_HEADERS = ("content-type", "etag", "last-modified", "content-language")
_BLOCK_STATUSES = {403: "403 Forbidden", 429: "429 Too Many Requests", 503: "503 Service Unavailable"}
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_CLOUDFLARE_CHALLENGE = re.compile(r"cf[-_]chl", re.IGNORECASE)
_CHARSET = re.compile(r"charset=([\w.-]+)", re.IGNORECASE)


@dataclass(frozen=True)
class FetchedPage:
    url: str  # normalized URL we asked for
    final_url: str  # after redirects
    status: int
    content_type: str
    headers: dict[str, str]
    html: str
    size: int  # body bytes on the wire after decompression
    fetched_at: datetime  # UTC


@dataclass(frozen=True)
class Skipped:
    url: str
    reason: str


@dataclass(frozen=True)
class Blocked:
    """The site, or robots.txt handling, told us to stop. The crawl ended here."""

    url: str
    status: int | None
    reason: str


CrawlEvent = FetchedPage | Skipped | Blocked


@dataclass
class CrawlResult:
    start_url: str
    pages: list[FetchedPage] = field(default_factory=list)
    skipped: list[Skipped] = field(default_factory=list)
    blocked: list[Blocked] = field(default_factory=list)


class PageCache(Protocol):
    """Where fetched pages are remembered. SQLite staging will implement this later."""

    def get(self, url: str) -> FetchedPage | None: ...

    def put(self, url: str, response: FetchedPage) -> None: ...


class MemoryCache:
    def __init__(self) -> None:
        self._pages: dict[str, FetchedPage] = {}

    def get(self, url: str) -> FetchedPage | None:
        return self._pages.get(url)

    def put(self, url: str, response: FetchedPage) -> None:
        self._pages[url] = response


class _Skip(Exception):
    """This one URL cannot be used. The crawl goes on."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Stop(Exception):
    """The crawl must end."""

    def __init__(self, blocked: Blocked) -> None:
        super().__init__(blocked.reason)
        self.blocked = blocked


def block_reason(status: int, headers: httpx.Headers, *, is_robots: bool = False) -> str | None:
    """Does this response (before reading the body) say the site does not want us?"""
    if "cf-mitigated" in headers:  # Cloudflare's own flag that it challenged or blocked this request
        return f"Cloudflare challenge (cf-mitigated: {headers['cf-mitigated']})"
    if is_robots and status in (401, 403):  # a refused robots.txt means "keep out", handled as rules
        return None
    return _BLOCK_STATUSES.get(status)


def challenge_reason(body: bytes, text: str) -> str | None:
    """Does a 200 HTML page turn out to be a challenge or block page instead of content?"""
    if len(body) < config.PICKER_MIN_HTML_BYTES:
        return f"HTML body is only {len(body)} bytes (under {config.PICKER_MIN_HTML_BYTES}), likely a block page"
    match = _TITLE.search(text)
    title = match.group(1).strip().lower() if match else ""
    if "just a moment" in title or _CLOUDFLARE_CHALLENGE.search(text):
        return "Cloudflare challenge page"
    if "access denied" in title and "Reference #" in text:
        return "Akamai access denied page"
    if "captcha" in title:
        return "captcha page"
    return None


class Fetcher:
    """State for one polite session: robots.txt per site, last request time per host, a page cache.

    `client`, `resolver`, `sleep`, `clock` and `rng` are injected so tests run with no network,
    no DNS and no real waiting.
    """

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        cache: PageCache | None = None,
        resolver: Resolver = system_resolver,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._owns_client = client is None
        self._client = client or _default_client()
        self._cache: PageCache = cache if cache is not None else MemoryCache()
        self._resolver = resolver
        self._sleep = sleep
        self._clock = clock
        self._rng = rng or random.Random()
        self._now = now
        self._policies: dict[tuple[str, str, int], RobotsPolicy] = {}
        self._last_request: dict[str, float] = {}

    def __enter__(self) -> "Fetcher":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def fetch_one(self, url: str, progress: Callable[[CrawlEvent], None] | None = None) -> CrawlResult:
        return self.crawl(url, max_pages=1, max_depth=0, progress=progress)

    def crawl(
        self,
        start_url: str,
        *,
        max_pages: int = config.PICKER_MAX_PAGES,
        max_depth: int = config.PICKER_MAX_DEPTH,
        progress: Callable[[CrawlEvent], None] | None = None,
    ) -> CrawlResult:
        """Breadth first, same host only. `progress` is called with each result as it happens."""
        result = CrawlResult(start_url)

        def record(event: CrawlEvent) -> None:
            if isinstance(event, FetchedPage):
                result.pages.append(event)
            elif isinstance(event, Skipped):
                result.skipped.append(event)
            else:
                result.blocked.append(event)
            if progress:
                progress(event)

        try:
            start = normalize_url(start_url)
        except UnsafeUrlError as error:
            record(Skipped(start_url, f"refused: {error}"))
            return result
        host = urlsplit(start).hostname or ""
        queue = deque([(start, 0)])
        queued = {start}  # every URL ever queued, so a page is never fetched twice
        while queue and len(result.pages) < max_pages:
            url, depth = queue.popleft()
            try:
                page = self._fetch_page(url, host)
            except _Skip as skip:
                record(Skipped(url, skip.reason))
                continue
            except _Stop as stop:
                record(stop.blocked)
                break  # a block ends everything, not just this page
            record(page)
            queued.add(page.final_url)
            if depth < max_depth:
                for link in extract_links(page.html, page.final_url):
                    if link not in queued and urlsplit(link).hostname == host:
                        queued.add(link)
                        queue.append((link, depth + 1))
        return result

    def _fetch_page(self, url: str, host: str) -> FetchedPage:
        cached = self._cache.get(url)
        if cached is not None:
            return cached
        response, final_url = self._get(url, host, is_robots=False)
        try:
            if response.status_code != 200:
                raise _Skip(f"HTTP {response.status_code}")
            content_type = response.headers.get("content-type", "")
            media_type = content_type.split(";")[0].strip().lower()
            if media_type not in _HTML_TYPES:
                raise _Skip(f"not HTML ({media_type or 'no content type'})")
            body = _read_body(response)
        finally:
            response.close()
        text = _decode(body, content_type)
        reason = challenge_reason(body, text)
        if reason:
            raise _Stop(Blocked(final_url, 200, reason))
        kept = {name: response.headers[name] for name in _KEPT_HEADERS if name in response.headers}
        page = FetchedPage(url, final_url, 200, content_type, kept, text, len(body), self._now())
        self._cache.put(url, page)
        return page

    def _get(self, url: str, host: str, *, is_robots: bool) -> tuple[httpx.Response, str]:
        """Open a response, following redirects by hand so every hop is checked like the first.

        Returns the open (streaming) response and its final URL. The caller closes it.
        """
        current = url
        for _ in range(config.PICKER_MAX_REDIRECTS + 1):
            try:
                target = check_url(current, self._resolver)
            except UnsafeUrlError as error:
                raise _Skip(f"refused: {error}") from error
            if target.host != host:
                raise _Skip(f"redirected to another host ({target.host})")
            if not is_robots and not self._policy(target).allows(target.url):
                raise _Skip("disallowed by robots.txt")
            response = self._send(target)
            reason = block_reason(response.status_code, response.headers, is_robots=is_robots)
            if reason:
                response.close()
                raise _Stop(Blocked(target.url, response.status_code, reason))
            location = response.headers.get("location")
            if response.status_code in _REDIRECT_STATUSES and location:
                response.close()
                current = urljoin(target.url, location)
                continue
            return response, target.url
        raise _Skip(f"more than {config.PICKER_MAX_REDIRECTS} redirects")

    def _policy(self, target: CheckedUrl) -> RobotsPolicy:
        """robots.txt for this site, fetched once through the same guarded path as everything else."""
        key = (target.scheme, target.host, target.port)
        if key in self._policies:
            return self._policies[key]
        robots_url = urlsplit(target.url)._replace(path="/robots.txt", query="").geturl()
        try:
            response, _ = self._get(robots_url, target.host, is_robots=True)
            try:
                text = _decode(_read_body(response), response.headers.get("content-type", ""))
            finally:
                response.close()
            policy = policy_from_response(response.status_code, text, config.ROBOTS_TOKEN)
        except (_Skip, RobotsUnavailable) as error:
            reason = error.reason if isinstance(error, _Skip) else str(error)
            raise _Stop(Blocked(robots_url, None, f"robots.txt could not be read ({reason}), not crawling")) from error
        self._policies[key] = policy
        return policy

    def _send(self, target: CheckedUrl) -> httpx.Response:
        """One request with polite retries. A retryable 5xx on the last try is returned as is."""
        backoffs = config.PICKER_RETRY_BACKOFF_SECONDS
        for attempt in range(len(backoffs) + 1):
            self._wait_turn(target.host)
            try:
                response = self._send_to_any_address(target)
            except httpx.TransportError as error:  # every checked address failed
                if attempt == len(backoffs):
                    raise _Skip(f"connection failed ({type(error).__name__})") from error
                self._sleep(backoffs[attempt])
                continue
            if response.status_code in config.PICKER_RETRY_STATUSES and attempt < len(backoffs):
                response.close()
                self._sleep(backoffs[attempt])
                continue
            return response
        raise AssertionError("unreachable: the last attempt returns or raises")

    def _send_to_any_address(self, target: CheckedUrl) -> httpx.Response:
        """Try each checked address in turn. A connection error moves to the next one, so an IPv6
        address on a PC with no IPv6 route does not hide a working IPv4 one. Only when all of them
        fail does the caller count a retry. Every address passed the guard, so any is safe to use.
        """
        error: httpx.TransportError | None = None
        for address in target.addresses:
            try:
                return self._client.send(_pinned_request(self._client, target, address), stream=True)
            except httpx.TransportError as failure:
                error = failure
        assert error is not None  # the guard never returns an empty address list
        raise error

    def _wait_turn(self, host: str) -> None:
        """Sleep so consecutive requests to one host are at least a random 1 to 2 s apart."""
        last = self._last_request.get(host)
        if last is not None:
            remaining = self._gap_seconds(host) - (self._clock() - last)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request[host] = self._clock()

    def _gap_seconds(self, host: str) -> float:
        delays = [p.crawl_delay for (_, h, _), p in self._policies.items() if h == host and p.crawl_delay]
        asked = max(delays, default=0.0)
        if asked > config.PICKER_CRAWL_DELAY_FLOOR:
            return asked  # the site asked for more than our default, so give it that
        return self._rng.uniform(*config.PICKER_DELAY_SECONDS)


def extract_links(html: str, page_url: str) -> list[str]:
    """Normalized http(s) links on a page, in page order, without repeats. The HTML is only parsed."""
    parser = _LinkParser()
    parser.feed(html)
    base = urljoin(page_url, parser.base) if parser.base else page_url
    links: dict[str, None] = {}
    for href in parser.hrefs:
        try:
            links[normalize_url(urljoin(base, href))] = None
        except UnsafeUrlError:
            continue  # mailto:, javascript:, user:pass@ links and the like
    return list(links)


class _LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hrefs: list[str] = []
        self.base: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        href = dict(attrs).get("href")
        if not href:
            return
        if tag == "a":
            self.hrefs.append(href)
        elif tag == "base" and self.base is None:
            self.base = href


def _default_client() -> httpx.Client:
    return httpx.Client(
        timeout=config.PICKER_TIMEOUT_SECONDS,
        follow_redirects=False,  # we follow by hand so each hop is guarded
        trust_env=False,  # a proxy from the environment would connect somewhere we did not check
        # No kept-alive connections: we connect by IP, and a pooled connection could be reused
        # for another host name on the same IP with the wrong certificate name.
        limits=httpx.Limits(max_keepalive_connections=0),
    )


def _pinned_request(client: httpx.Client, target: CheckedUrl, ip: str) -> httpx.Request:
    """A request that connects to one of the IPs the guard checked, not to the name again.

    The URL carries the IP; the Host header and TLS name (SNI and certificate check) carry the real
    host name, so the site and its certificate see what they expect.
    """
    ip_netloc = f"[{ip}]" if ":" in ip else ip
    host = f"[{target.host}]" if ":" in target.host else target.host
    default_port = 443 if target.scheme == "https" else 80
    return client.build_request(
        "GET",
        f"{target.scheme}://{ip_netloc}:{target.port}{target.path_and_query}",
        headers={
            "User-Agent": config.USER_AGENT,
            "Host": host if target.port == default_port else f"{host}:{target.port}",
        },
        extensions={"sni_hostname": target.host},
    )


def _read_body(response: httpx.Response) -> bytes:
    """Read the body, giving up past the size cap. Too big is skipped, never cut short."""
    cap = config.PICKER_MAX_BODY_BYTES
    declared = response.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > cap:
        raise _Skip(f"body is {int(declared):,} bytes, over the {cap:,} byte limit")
    body = bytearray()
    try:
        for block in response.iter_bytes():
            body += block
            if len(body) > cap:  # content-length can be missing or wrong
                raise _Skip(f"body is over the {cap:,} byte limit")
    except httpx.RequestError as error:
        raise _Skip(f"download failed ({type(error).__name__})") from error
    return bytes(body)


def _decode(body: bytes, content_type: str) -> str:
    match = _CHARSET.search(content_type)
    try:
        return body.decode(match.group(1) if match else "utf-8", errors="replace")
    except LookupError:  # a charset name Python does not know
        return body.decode("utf-8", errors="replace")
