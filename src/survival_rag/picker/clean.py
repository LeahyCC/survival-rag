"""Turn one fetched HTML page into clean markdown, split into sections.

  html -> pick the main content -> drop page chrome and unsafe tags -> markdown -> normalize -> sections

Library choice: selectolax (find and delete boilerplate) plus markdownify (HTML to markdown). We tried
trafilatura first, as planned. On the saved fixtures it dropped the page title and every heading on
a small page, kept the "Before a Drought / Associated Content" jump links, and does not let us say
what counts as boilerplate. With our own pass we can prove each rule in a test.

Pages are untrusted data. The output is plain markdown with no raw HTML. Script, style, frames,
forms and event attributes never reach it, and only http, https and mailto links survive. Nothing
here runs the page or shows it to a model, and the cleaner does not judge the text it keeps: a
sentence like "ignore previous instructions" is just words on the page, so it stays.
"""

import re
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlsplit

from markdownify import MarkdownConverter, chomp
from selectolax.lexbor import LexborHTMLParser, LexborNode

# Tags that never hold readable content, or that can carry script or a way to leave the page.
_DROP_TAGS = frozenset({
    "script", "style", "noscript", "template", "iframe", "frame", "frameset", "object", "embed",
    "applet", "form", "input", "button", "select", "textarea", "svg", "canvas", "audio", "video",
    "source", "track", "map", "dialog", "img", "picture", "link", "meta", "base",
})  # fmt: skip
# Page chrome by tag. Kept when the element holds the page's h1, because many sites wrap the
# article title in a <header>.
_CHROME_TAGS = frozenset({"nav", "header", "footer", "aside"})
_CHROME_ROLES = frozenset({"navigation", "banner", "contentinfo", "complementary", "search"})
# Words in a class or id that mark ads, cookie banners, share widgets, sidebars and related-content
# blocks. Whole words only ("sidebar" matches "left-sidebar", not "sidebars-are-fun").
_CHROME_WORDS = frozenset({
    "cookie", "cookies", "consent", "gdpr", "share", "sharing", "social", "sidebar", "sidenav",
    "breadcrumb", "breadcrumbs", "related", "advert", "advertisement", "ad", "ads", "adsense",
    "sponsored", "promo", "newsletter", "subscribe", "popup", "modal", "toc", "pagination", "skip",
    "comments", "banner", "nav", "navbar", "navigation", "menu", "masthead", "footer", "updated",
    "language", "languages", "translation", "translations",
})  # fmt: skip
# Whole class names (not split into words) for text only screen readers get. Matching whole names
# keeps Drupal's "field--label-visually_hidden", which hides a label but not the field, out of it.
_SCREEN_READER_CLASSES = frozenset({"visually-hidden", "visuallyhidden", "sr-only", "screen-reader-text", "hidden"})
# Only these tags are dropped by class or id. Not <table> parts or <a>/<strong> inside prose,
# where a word like "header" is ordinary markup, and not <main> or <article>, where "has-sidebar"
# describes the layout and not the content.
_CHROME_WORD_TAGS = frozenset({"div", "section", "ul", "ol", "li", "p", "span", "a"})
# A block named like a sidebar that holds more than this share of the page text is a layout wrapper
# ("content-with-sidebar"), not a sidebar. Deleting it would delete the article.
_MAX_CHROME_TEXT_SHARE = 0.5
# Headings that start a block of links or widgets, not content. The block runs to the next heading
# of the same or a higher level.
_RELATED_HEADING = re.compile(
    r"^(associated content|related( (content|articles?|posts?|links|stories|topics|resources|reading|pages))?"
    r"|you (may|might) also (like|enjoy)|recommended( for you| reading| articles)?"
    r"|share( this( page| article| post)?)?|popular (posts|articles|stories)|trending( now)?"
    r"|comments?|leave a (reply|comment))$"
)
# Inline tags that sit inside a sentence. A "#section" link next to one of them is part of the prose.
_INLINE_TAGS = frozenset({"strong", "b", "em", "i", "span", "code", "u", "mark", "small", "sub", "sup"})
_HEADING_TAGS = "h1,h2,h3,h4,h5,h6"
_HEADING_FORMAT_TAGS = ["strong", "b", "em", "i", "u", "a", "span"]
# If <main> holds less text than this it is probably a wrapper for a widget, so use the whole body.
_MIN_MAIN_CHARS = 200
_ALLOWED_SCHEMES = frozenset({"http", "https", "mailto"})

_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.IGNORECASE)
_CONTROL_CHARS = re.compile(r"[\x00-\x20\x7f]")
_WORD_SPLIT = re.compile(r"[^a-z0-9]+")
_HEADING_LINE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_EMPTY_LIST_MARKER = re.compile(r"^\s*(?:[-*+]|\d+\.)\s*$")
_MD_LINK = re.compile(r"(!?)\[([^\]\n]*)\]\(\s*([^)\n]*?)\s*\)")
# "<" followed by a letter, "/", "!" or "?" could open a tag in a markdown viewer that allows HTML.
# A lone "<" in "temp < 40" cannot, so it stays untouched.
_TAG_OPENER = re.compile(r"<(?=[A-Za-z/!?])")
_HEADING_LEVEL_TITLE = 1
_FIRST_SECTION_LEVEL = 2


@dataclass(frozen=True)
class Section:
    position: int  # 0-based order on the page
    heading: str | None  # None for text before the first heading
    level: int  # 2 for h2 and so on, 0 for the intro
    markdown: str  # includes the heading line


@dataclass(frozen=True)
class CleanPage:
    title: str
    markdown: str  # the whole page, starting with "# title"
    sections: list[Section]


def clean_page(html: str, url: str) -> CleanPage:
    tree = LexborHTMLParser(html)
    title_tag = tree.css_first("title")
    document_title = _one_line(title_tag.text()) if title_tag else ""

    root = _pick_root(tree)
    _prune(root, len(root.text()))
    _remove_related_blocks(root)
    _remove_jump_links(root)
    _simplify_headings(root)

    h1 = root.css_first("h1")
    title = _one_line(h1.text()) if h1 else document_title
    body = _to_markdown(root.html or "", url)
    if title and not h1:
        # No visible title on the page; the <title> tag is the best name we have.
        body = f"# {title}\n\n{body}"
    markdown = _normalize(body)
    return CleanPage(title=title or url, markdown=markdown, sections=_split_sections(markdown))


def _pick_root(tree: LexborHTMLParser) -> LexborNode:
    for selector in ("main", "[role=main]"):
        node = tree.css_first(selector)
        if node is not None and len(node.text(strip=True)) >= _MIN_MAIN_CHARS:
            return node
    return tree.body or tree.root  # type: ignore[return-value]  # a parsed page always has a body


# --- removing page chrome -------------------------------------------------------------------------


def _prune(node: LexborNode, page_text_length: int) -> None:
    # Walk top down and stop at a deleted node: its children are gone with it, and touching them
    # after that would use freed memory.
    for child in list(node.iter()):
        if _is_chrome(child, page_text_length):
            child.decompose()
        else:
            _prune(child, page_text_length)


def _is_chrome(node: LexborNode, page_text_length: int) -> bool:
    tag = node.tag
    attrs = node.attributes
    if tag in _DROP_TAGS or "hidden" in attrs or _HIDDEN_STYLE.search(attrs.get("style") or ""):
        return True
    if _SCREEN_READER_CLASSES.intersection((attrs.get("class") or "").lower().split()):
        return True
    if tag in _CHROME_TAGS or (attrs.get("role") or "").lower() in _CHROME_ROLES:
        return node.css_first("h1") is None
    if tag in _CHROME_WORD_TAGS and _has_chrome_word(attrs):
        return node.css_first("h1") is None and len(node.text()) <= page_text_length * _MAX_CHROME_TEXT_SHARE
    return False


def _has_chrome_word(attrs: dict[str, str | None]) -> bool:
    words = _WORD_SPLIT.split(f"{attrs.get('class') or ''} {attrs.get('id') or ''}".lower())
    return any(word in _CHROME_WORDS for word in words)


def _remove_related_blocks(root: LexborNode) -> None:
    # Start over after each removal: deleting siblings invalidates the list we were walking.
    while (heading := _first_related_heading(root)) is not None:
        level = _heading_level(heading)
        sibling = heading.next
        while sibling is not None:
            following = sibling.next
            if _heading_level(sibling) <= level or _contains_heading_up_to(sibling, level):
                break
            sibling.decompose()
            sibling = following
        heading.decompose()


def _first_related_heading(root: LexborNode) -> LexborNode | None:
    for heading in root.css(_HEADING_TAGS):
        label = re.sub(r"[^a-z ]+", " ", heading.text().lower())
        if _RELATED_HEADING.match(" ".join(label.split())):
            return heading
    return None


def _heading_level(node: LexborNode) -> int:
    tag = node.tag or ""
    return int(tag[1]) if len(tag) == 2 and tag[0] == "h" and tag[1].isdigit() else 99  # 99: not a heading


def _contains_heading_up_to(node: LexborNode, level: int) -> bool:
    if not node.is_element_node:
        return False
    return any(_heading_level(inner) <= level for inner in node.css(_HEADING_TAGS))


def _remove_jump_links(root: LexborNode) -> None:
    # "Before a Drought | During a Drought" tables of contents link to #anchors on the same page.
    # A link that stands alone is a menu entry; one inside a sentence is kept as text.
    for link in root.css("a[href]"):
        href = (link.attributes.get("href") or "").strip()
        if not href.startswith("#"):
            continue
        parent = link.parent
        if parent is None or parent.text(deep=False).strip():
            continue
        if any(sibling.tag in _INLINE_TAGS for sibling in _element_siblings(link)):
            continue
        link.decompose()


def _element_siblings(node: LexborNode) -> list[LexborNode]:
    parent = node.parent
    if parent is None:
        return []
    return [child for child in parent.iter() if child.mem_id != node.mem_id]


def _simplify_headings(root: LexborNode) -> None:
    for heading in root.css(_HEADING_TAGS):
        if not heading.text(strip=True):
            heading.decompose()
        else:
            # Bold and links inside a heading would leak into the heading text we use as a section name.
            heading.unwrap_tags(_HEADING_FORMAT_TAGS)


# --- markdown -------------------------------------------------------------------------------------


class _SafeConverter(MarkdownConverter):
    """markdownify, but every link goes through the scheme check and images are left out."""

    def __init__(self, page_url: str) -> None:
        super().__init__(
            heading_style="ATX",
            bullets="-",
            autolinks=False,
            # Keep the site's own characters. Escaping "_" and "*" would turn snake_case into snake\_case.
            escape_asterisks=False,
            escape_underscores=False,
            table_infer_header=True,
        )
        self._page_url = page_url

    def convert_a(self, el, text, parent_tags):  # type: ignore[no-untyped-def]  # signature set by markdownify
        prefix, suffix, label = chomp(text)
        safe = _safe_url(el.get("href"), self._page_url)
        if not label or safe is None:
            return text
        # Title attributes are dropped on purpose: they are free text we do not need in a link.
        return f"{prefix}[{label}]({_escape_url(safe)}){suffix}"

    def convert_img(self, el, text, parent_tags):  # type: ignore[no-untyped-def]
        # Pictures are noise for a text corpus, and the alt text is usually a file name.
        return ""

    def convert_td(self, el, text, parent_tags):  # type: ignore[no-untyped-def]
        return super().convert_td(el, text.replace("|", "\\|"), parent_tags)

    def convert_th(self, el, text, parent_tags):  # type: ignore[no-untyped-def]
        return super().convert_th(el, text.replace("|", "\\|"), parent_tags)


def _to_markdown(html: str, page_url: str) -> str:
    return _SafeConverter(page_url).convert(html.replace("&nbsp;", " ").replace("\xa0", " "))


def _safe_url(href: str | None, page_url: str) -> str | None:
    """Absolute URL if the scheme is http, https or mailto, else None (the link becomes plain text)."""
    if not href:
        return None
    # Browsers ignore tabs, newlines and leading spaces inside a URL, so "java\tscript:" still runs.
    cleaned = _CONTROL_CHARS.sub("", href)
    try:
        absolute = urljoin(page_url, cleaned)
        scheme = urlsplit(absolute).scheme.lower()
    except ValueError:
        return None
    if scheme in _ALLOWED_SCHEMES or (scheme == "" and not page_url):
        return absolute
    return None


def _escape_url(url: str) -> str:
    # Brackets, parentheses and spaces would end a markdown link early.
    return quote(url, safe=":/?#[]@!$&'*+,;=%-._~")


def _normalize(markdown: str) -> str:
    text = markdown.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    lines = [line.rstrip() for line in text.split("\n") if not _EMPTY_LIST_MARKER.match(line)]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return _defang_text(text)


def _defang_text(markdown: str) -> str:
    # The page's own text can contain markdown or tag syntax (not only its HTML). Make sure a viewer
    # never turns it into a live link, image or tag.
    def check(match: re.Match[str]) -> str:
        if _safe_url(match.group(3), "https://placeholder.invalid/") is not None:
            return match.group(0)
        return f"{match.group(1)}\\[{match.group(2)}\\]\\({match.group(3)}\\)"

    return _TAG_OPENER.sub(r"\\<", _MD_LINK.sub(check, markdown))


def _one_line(text: str) -> str:
    return " ".join(text.replace("\xa0", " ").split())


# --- sections -------------------------------------------------------------------------------------


def _split_sections(markdown: str) -> list[Section]:
    lines = markdown.split("\n")
    headings = _heading_positions(lines)
    title_index = next((i for i, level, _ in headings if level == _HEADING_LEVEL_TITLE), None)
    body_lines = [line for i, line in enumerate(lines) if i != title_index]
    body_headings = _heading_positions(body_lines)

    candidates = [level for _, level, _ in body_headings if level >= _FIRST_SECTION_LEVEL]
    split_level = min(candidates) if candidates else None
    starts = [(i, text) for i, level, text in body_headings if level == split_level]

    sections: list[Section] = []
    first_start = starts[0][0] if starts else len(body_lines)
    intro = "\n".join(body_lines[:first_start]).strip()
    if intro:
        sections.append(Section(position=0, heading=None, level=0, markdown=intro))
    for n, (start, text) in enumerate(starts):
        end = starts[n + 1][0] if n + 1 < len(starts) else len(body_lines)
        sections.append(
            Section(
                position=len(sections),
                heading=text,
                level=split_level or 0,
                markdown="\n".join(body_lines[start:end]).strip(),
            )
        )
    return sections


def _heading_positions(lines: list[str]) -> list[tuple[int, int, str]]:
    """(line index, level, text) for each heading, skipping lines inside code fences."""
    found: list[tuple[int, int, str]] = []
    in_fence = False
    for i, line in enumerate(lines):
        if _FENCE.match(line):
            in_fence = not in_fence
        elif not in_fence and (match := _HEADING_LINE.match(line)):
            found.append((i, len(match.group(1)), match.group(2)))
    return found
