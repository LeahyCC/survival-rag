"""SSRF guard: decide whether a URL may be requested at all.

Scraped pages are untrusted, so any link on them (or any redirect) might point at this PC or the
home network (127.0.0.1, 192.168.x.x, the Tailscale range, a cloud metadata address).
Every request, and every redirect hop, goes through `check_url` first.

The rule is one line: every address the host resolves to must be `is_global`. Checking the resolved
addresses (not the text of the URL) is what catches odd spellings like http://2130706433/.
"""

import ipaddress
import re
import socket
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import SplitResult, urlsplit

# host, port -> addresses as text. Injected in tests so they never touch DNS.
Resolver = Callable[[str, int], list[str]]

IpAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

_DEFAULT_PORTS = {"http": 80, "https": 443}
# Dotted or bare numbers, decimal or 0x hex: 2130706433, 0x7f000001, 127.1. inet_aton reads all of
# these the way a browser or libc would, which ipaddress.ip_address does not.
_ODD_IPV4 = re.compile(r"^(0x[0-9a-f]+|\d+)(\.(0x[0-9a-f]+|\d+)){0,3}$", re.IGNORECASE)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class UnsafeUrlError(ValueError):
    """The URL must not be requested. The message says why, in plain words."""


@dataclass(frozen=True)
class CheckedUrl:
    """A URL that passed the guard, with the addresses that were checked.

    Connect to one of `addresses`, not to the host name again: a second DNS lookup could
    return something different from the one we just approved (DNS rebinding).
    """

    url: str  # normalized
    scheme: str
    host: str
    port: int
    path_and_query: str
    addresses: tuple[str, ...]


def system_resolver(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise UnsafeUrlError(f"cannot resolve {host}: {error}") from error
    # sockaddr[0] can carry an IPv6 scope ("fe80::1%eth0"); the scope is not part of the address.
    return list(dict.fromkeys(str(info[4][0]).split("%")[0] for info in infos))


def normalize_url(url: str) -> str:
    """Canonical text for a URL, so the same page is never queued twice.

    Lowercase scheme and host, default port dropped, empty path becomes "/", #fragment removed.
    Raises UnsafeUrlError for anything that is not a plain http(s) URL.
    """
    return _normalized_parts(url).geturl()


def check_url(url: str, resolver: Resolver = system_resolver) -> CheckedUrl:
    """Raise UnsafeUrlError unless every address behind the URL's host is public."""
    parts = _normalized_parts(url)
    host = parts.hostname or ""
    port = parts.port or _DEFAULT_PORTS[parts.scheme]
    addresses = _resolve(host, port, resolver)
    for address in addresses:
        if not is_public(address):
            raise UnsafeUrlError(f"{host} resolves to {address}, which is not a public address")
    path_and_query = parts.path + (f"?{parts.query}" if parts.query else "")
    return CheckedUrl(parts.geturl(), parts.scheme, host, port, path_and_query, tuple(addresses))


def is_public(address: str) -> bool:
    try:
        ip = _unwrap(ipaddress.ip_address(address))
    except ValueError:
        return False
    return ip.is_global and not ip.is_multicast


def _unwrap(ip: IpAddress) -> IpAddress:
    """Look through IPv6 forms that carry an IPv4 address: ::ffff:127.0.0.1 is just 127.0.0.1."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return ip.ipv4_mapped
        if ip.sixtofour:
            return ip.sixtofour
        if ip in _NAT64:
            return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return ip


def _resolve(host: str, port: int, resolver: Resolver) -> list[str]:
    """Literal IPs are read directly; names go to the resolver."""
    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        pass
    if _ODD_IPV4.match(host):
        try:
            return [socket.inet_ntoa(socket.inet_aton(host))]
        except OSError as error:
            raise UnsafeUrlError(f"{host} is not a valid address") from error
    addresses = resolver(host, port)
    if not addresses:
        raise UnsafeUrlError(f"{host} did not resolve to any address")
    return addresses


def _normalized_parts(url: str) -> SplitResult:
    try:
        parts = urlsplit(url.strip())
        host = parts.hostname
        port = parts.port
    except ValueError as error:
        raise UnsafeUrlError(f"not a valid URL: {error}") from error
    if parts.scheme.lower() not in _DEFAULT_PORTS:
        raise UnsafeUrlError(f"only http and https are allowed, not '{parts.scheme}'")
    if "@" in parts.netloc:
        # user:pass@host also hides the real host from a quick read, so it is never worth allowing.
        raise UnsafeUrlError("URLs with a user name or password are not allowed")
    if not host:
        raise UnsafeUrlError("the URL has no host")
    try:
        host = host.rstrip(".").encode("idna").decode("ascii")
    except UnicodeError as error:
        raise UnsafeUrlError(f"bad host name: {host}") from error
    scheme = parts.scheme.lower()
    shown_host = f"[{host}]" if ":" in host else host
    netloc = shown_host if port in (None, _DEFAULT_PORTS[scheme]) else f"{shown_host}:{port}"
    return SplitResult(scheme, netloc, parts.path or "/", parts.query, "")
