"""Shared fakes for the Corpus Picker tests: a fake site on httpx.MockTransport, a fake clock, a fake DNS."""

import random
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from survival_rag.picker.fetch import Fetcher, PageCache

PUBLIC_IP = "93.184.216.34"
Route = httpx.Response | Callable[[httpx.Request], httpx.Response]


class FakeClock:
    """Time only moves when the code under test sleeps, so nothing really waits."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@dataclass(frozen=True)
class Seen:
    host: str  # the Host header: the name the site was asked for
    path: str
    connected_to: str  # the address the request was actually sent to
    at: float  # fake clock reading


class FakeSite:
    """Routes are keyed by path. Unknown paths and a missing robots.txt answer 404."""

    def __init__(self, routes: dict[str, Route], clock: FakeClock) -> None:
        self.routes = routes
        self._clock = clock
        self.requests: list[Seen] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode()
        self.requests.append(Seen(request.headers["host"], path, request.url.host, self._clock()))
        route = self.routes.get(path)
        if route is None:
            return httpx.Response(404, text="not found")
        return route(request) if callable(route) else route

    def paths(self, include_robots: bool = False) -> list[str]:
        return [r.path for r in self.requests if include_robots or r.path != "/robots.txt"]


def html(*links: str, title: str = "A page", filler: int = 600) -> httpx.Response:
    """A page long enough to pass the "suspiciously short" check."""
    anchors = "".join(f'<a href="{href}">link</a>' for href in links)
    body = f"<html><head><title>{title}</title></head><body>{anchors}<p>{'text ' * (filler // 5)}</p></body></html>"
    return httpx.Response(200, text=body, headers={"content-type": "text/html; charset=utf-8"})


def public_dns(host: str, port: int) -> list[str]:
    return [PUBLIC_IP]


def make(
    routes: dict[str, Route],
    *,
    resolver: Callable[[str, int], list[str]] = public_dns,
    cache: PageCache | None = None,
) -> tuple[Fetcher, FakeSite, FakeClock]:
    clock = FakeClock()
    site = FakeSite(routes, clock)
    fetcher = Fetcher(
        client=httpx.Client(transport=httpx.MockTransport(site)),
        cache=cache,
        resolver=resolver,
        sleep=clock.sleep,
        clock=clock,
        rng=random.Random(7),
    )
    return fetcher, site, clock
