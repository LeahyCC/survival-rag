"""robots.txt rules, parsed with protego.

The stdlib urllib.robotparser does not understand the `*` and `$` wildcards that Google and most
modern sites use (ready.gov has `Disallow: /*/media/oembed`), so it would let us crawl pages the
site asked us not to. protego follows the same rules Google documents.

This module only turns "what robots.txt said" into yes or no. Fetching the file is fetch.py's job,
so it goes through the same guarded client as every other request.
"""

from dataclasses import dataclass

from protego import Protego


class RobotsUnavailable(Exception):
    """robots.txt gave an answer we cannot read as rules (a server error). Do not crawl."""


@dataclass(frozen=True)
class RobotsPolicy:
    _rules: Protego | None  # None means "no rules": everything allowed or everything denied
    _allow_all: bool
    token: str

    @property
    def crawl_delay(self) -> float | None:
        if self._rules is None:
            return None
        delay = self._rules.crawl_delay(self.token)
        return float(delay) if delay is not None else None

    def allows(self, url: str) -> bool:
        if self._rules is None:
            return self._allow_all
        return bool(self._rules.can_fetch(url, self.token))


def policy_from_response(status: int, text: str, token: str) -> RobotsPolicy:
    """Turn the robots.txt response into a policy. Raises RobotsUnavailable on a 5xx.

    A missing file (404 and other 4xx) means no rules, as RFC 9309 says. A server error means we
    cannot tell, so we do not guess. A refused file (401 or 403) is our own conservative choice:
    RFC 9309 would allow everything, but a site that refuses robots.txt probably does not want
    us, so we keep out.
    """
    if status == 200:
        return RobotsPolicy(Protego.parse(text), True, token)
    if status in (401, 403):
        return RobotsPolicy(None, False, token)
    if 400 <= status < 500:  # 404, 410 and the rest: there is no robots.txt
        return RobotsPolicy(None, True, token)
    raise RobotsUnavailable(f"robots.txt returned HTTP {status}")
