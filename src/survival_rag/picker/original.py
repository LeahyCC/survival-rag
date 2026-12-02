"""Make a stored page safe to show next to its cleaned text, as a look at what the site really had.

  stored raw HTML -> remove what runs or loads -> HTML for a sandboxed iframe

This is the second of three layers. The iframe itself is sandboxed (no scripts, no forms, an opaque
origin) and the response carries a Content-Security-Policy that blocks every load. This function is
for the cases those two do not cover, and so that a mistake in one layer is not the only wall:

- A <meta http-equiv=refresh> still navigates a sandboxed frame, so the frame would load the live
  site. That is the one thing the picker must never do from a stored page.
- <base> would turn every relative address into an address on the live site.
- A stylesheet rule like url(https://...) or @import is a request to the site as well, so those are
  cut from <style> blocks and style attributes.
- A link or image that points off the page would be a request to the site, or a click away from the
  stored copy. Only same-page "#" links and inline "data:image" pictures stay.

Nothing here runs or fetches the page. It parses text and writes text.
"""

import re

from selectolax.lexbor import LexborHTMLParser

# Elements that run code, load another document, or change where relative addresses point.
_REMOVED_ELEMENTS = (
    "script, noscript, base, link, iframe, frame, frameset, object, embed, applet, template,"
    " meta[http-equiv]"
)

# Attributes that hold an address of any kind. href is allowed back only for "#fragment" links, and
# src only for inline pictures. The rest have no use in a stored preview, so they go.
_ALWAYS_REMOVED_ATTRIBUTES = frozenset({
    "srcset", "action", "formaction", "data", "poster", "background", "ping", "manifest", "cite",
    "longdesc", "srcdoc", "codebase", "archive", "target",
})  # fmt: skip
# srcset is dropped whole: its value is a comma list with its own sizes, and a data: address can hold
# commas, so splitting it safely to keep the good candidates is more code than a preview is worth.
_LINK_ATTRIBUTES = frozenset({"href", "xlink:href"})
_INLINE_IMAGE = re.compile(r"^\s*data:image/", re.IGNORECASE)
# CSS escapes (a backslash and hex code in place of a letter) can spell these words in ways this does not match. That is why the response's
# Content-Security-Policy also blocks every load: this makes the page honest, the policy makes it safe.
_CSS_URL = re.compile(r"url\s*\((?:[^()]|\([^)]*\))*\)", re.IGNORECASE)
_CSS_IMPORT = re.compile(r"@import[^;{}]*;?", re.IGNORECASE)


def sanitize_original(raw_html: str) -> str:
    tree = LexborHTMLParser(raw_html)
    # Look the next one up each time: removing a node frees its children, so a list made up front
    # could hold nodes that are already gone.
    while (node := tree.css_first(_REMOVED_ELEMENTS)) is not None:
        node.decompose()
    for style in tree.css("style"):
        style.inner_html = _strip_css_loads(style.text(deep=True))
    for node in tree.css("*"):
        for name, value in list(node.attributes.items()):
            if _should_drop(name, value or ""):
                del node.attrs[name]
            elif name == "style" and value:
                node.attrs[name] = _strip_css_loads(value)
    return tree.html or ""


def _strip_css_loads(css: str) -> str:
    return _CSS_IMPORT.sub("", _CSS_URL.sub("none", css))


def _should_drop(name: str, value: str) -> bool:
    if name.startswith("on") or name in _ALWAYS_REMOVED_ATTRIBUTES:
        return True
    if name in _LINK_ATTRIBUTES:
        return not value.strip().startswith("#")
    if name == "src":
        return _INLINE_IMAGE.match(value) is None
    return False
