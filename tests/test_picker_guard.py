import httpx
import pytest

from picker_fakes import PUBLIC_IP, html, make
from survival_rag.picker.guard import UnsafeUrlError, check_url, is_public, normalize_url

DNS = {
    "localhost": ["127.0.0.1", "::1"],
    "internal.example.com": ["10.0.0.5"],
    "mixed.example.com": [PUBLIC_IP, "192.168.1.9"],  # one good answer must not hide a bad one
}


def fake_dns(host: str, port: int) -> list[str]:
    return DNS.get(host, [PUBLIC_IP])


def no_dns(host: str, port: int) -> list[str]:
    raise AssertionError(f"{host} is an IP literal and must not need DNS")


REJECTED = [
    "http://127.0.0.1/",
    "http://localhost/",
    "http://[::1]/",
    "http://0.0.0.0/",
    "http://10.0.0.1/",
    "http://192.168.1.1/",
    "http://169.254.169.254/",
    "http://100.64.0.1/",
    "http://2130706433/",
    "http://0x7f000001/",
    "http://127.1/",
    "http://[::ffff:127.0.0.1]/",
    "http://[fc00::1]/",
    "http://[fe80::1]/",
    "http://[64:ff9b::7f00:1]/",
    "http://internal.example.com/",
    "http://mixed.example.com/",
    "http://user:pass@www.example.com/",
    "ftp://www.example.com/file",
    "file:///etc/passwd",
    "javascript:alert(1)",
]


@pytest.mark.parametrize("url", REJECTED)
def test_guard_rejects_unsafe_urls(url: str):
    with pytest.raises(UnsafeUrlError):
        check_url(url, fake_dns)


@pytest.mark.parametrize("url", REJECTED)
def test_nothing_is_sent_for_an_unsafe_url(url: str):
    fetcher, site, _ = make({"/": html()}, resolver=fake_dns)
    result = fetcher.fetch_one(url)
    assert site.requests == []  # not even robots.txt
    assert result.pages == []
    assert len(result.skipped) == 1


def test_ip_literals_are_judged_without_dns():
    for url in ("http://2130706433/", "http://127.1/", "http://[::ffff:127.0.0.1]/"):
        with pytest.raises(UnsafeUrlError):
            check_url(url, no_dns)


def test_public_host_is_allowed_and_the_checked_address_is_returned():
    checked = check_url("https://www.example.com:8443/a?b=1#frag", fake_dns)
    assert checked.addresses == (PUBLIC_IP,)
    assert (checked.host, checked.port, checked.path_and_query) == ("www.example.com", 8443, "/a?b=1")


@pytest.mark.parametrize("address", ["8.8.8.8", "2606:4700:4700::1111"])
def test_global_addresses_are_public(address: str):
    assert is_public(address)


def test_redirect_to_a_private_address_is_refused():
    fetcher, site, _ = make({"/": httpx.Response(302, headers={"location": "http://127.0.0.1/"})})
    result = fetcher.fetch_one("http://www.example.com/")
    assert result.pages == []
    assert "not a public address" in result.skipped[0].reason
    assert {r.connected_to for r in site.requests} == {PUBLIC_IP}  # nothing was sent to 127.0.0.1


def test_redirect_whose_name_resolves_privately_is_refused():
    # Same name every time, but DNS answers differently on the third lookup (page, robots.txt, redirect hop).
    answers = iter([[PUBLIC_IP], [PUBLIC_IP], ["10.0.0.5"]])
    fetcher, site, _ = make({"/": httpx.Response(302, headers={"location": "/next"}), "/next": html()}, resolver=lambda h, p: next(answers))
    result = fetcher.fetch_one("http://www.example.com/")
    assert result.pages == []
    assert "not a public address" in result.skipped[0].reason
    assert "/next" not in site.paths()


def test_connection_is_pinned_to_the_address_that_was_checked():
    fetcher, site, _ = make({"/": html()})
    fetcher.fetch_one("http://www.example.com/")
    assert {(r.host, r.connected_to) for r in site.requests} == {("www.example.com", PUBLIC_IP)}


def test_normalize_makes_equal_urls_equal():
    same = ["HTTP://WWW.Ready.gov/drought#top", "http://www.ready.gov:80/drought", "http://www.ready.gov./drought"]
    assert {normalize_url(u) for u in same} == {"http://www.ready.gov/drought"}
    assert normalize_url("https://www.ready.gov") == "https://www.ready.gov/"
    assert normalize_url("https://www.ready.gov/a?b=1") == "https://www.ready.gov/a?b=1"
