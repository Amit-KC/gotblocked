"""Layer 3: generic checks for pages no rule names. Low confidence only.

They run on success and redirect statuses, after the rules. Precision over recall:
calling a healthy page blocked is worse than missing a block.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlsplit

from gotblocked.page import Page
from gotblocked.verdict import Kind

JS_SHELL_MAX_VISIBLE_CHARS = 600
"""A page that asks for JavaScript is only a shell if there's almost nothing else to read."""

APP_SHELL_MAX_TEXT = 40
"""Readable characters, besides the title, that an app shell may have. Measured on
Common Crawl: 40 catches most silent shells and flags no real page; 100 starts to."""

_APP_MARKERS = (
    'id="root"',
    "id='root'",
    'id="app"',
    "id='app'",
    'id="__next"',
    'id="__nuxt"',
    'id="___gatsby"',
    'id="svelte"',
    "ng-app",
    "ng-controller",
    "<app-root",
    'type="module"',
)
"""Signs of a page rendered by a JavaScript framework: its mount point or its bundle."""
_TEXT_AFTER_TAG_RE = re.compile(r"<(/?)([a-zA-Z][\w:-]*)[^>]*>([^<]*[^<\s][^<]*)")
"""A tag followed by a text node with something besides whitespace in it."""
_HIDDEN_TAGS = frozenset({"script", "style", "template", "svg", "title"})
"""Blocks whose text isn't read: the same ones `visible_text` leaves out, so the quick
count and the exact measurement agree on what counts."""
_CONTENT_START_RE = re.compile(r"</title\s*>|<body\b|</head\s*>", re.I)

_JS_PHRASE_RE = re.compile(
    r"(?:enable|turn on|activate)\s+javascript"
    r"|javascript\s+(?:is|must be)\s+(?:required|enabled|disabled|turned off)"
    r"|(?:requires|need|needs)\s+javascript",
    re.I,
)
_LOGIN_PATH_RE = re.compile(
    r"/(?:log-?in|sign-?in|signin|login|auth/login|accounts/login|session/new|sso)(?:/|$)", re.I
)
_RETURN_TO_KEYS = frozenset(
    {"next", "destination", "continue", "goto", "came_from", "service", "target", "from", "back"}
)
"""Query parameters that send you back after logging in: /login?next=/orders."""
_DENIED_TITLE_RE = re.compile(r"^\s*(?:access denied|forbidden|403 forbidden)\b", re.I)
_NOT_FOUND_TITLE_RE = re.compile(
    r"^\s*(?:error\s*)?(?:404\b|(?:the\s+)?page\s+(?:was\s+)?not\s+found|not\s+found\b)", re.I
)


def asks_for_javascript(text: str, *, lowered: bool = False) -> bool:
    """Whether `text` asks the reader to enable JavaScript.

    Finds the literal word first: running the phrase regex over a whole 64 KB page
    is about 6 ms, the literal search microseconds. Pass `lowered=True` with an
    already-lowercased text (Page.lowered, shared with other checks).
    """
    low = text if lowered else text.lower()
    at = low.find("javascript")
    while at != -1:
        if _JS_PHRASE_RE.search(low, max(0, at - 20), at + 40):
            return True
        at = low.find("javascript", at + len("javascript"))
    return False


def is_login_url(url: str | None) -> bool:
    """Whether `url` points at a login page (/login, /signin, /accounts/login...)."""
    return bool(url) and _LOGIN_PATH_RE.search(urlsplit(url or "").path) is not None


def _has_return_to(url: str) -> bool:
    for key, _ in parse_qsl(urlsplit(url).query, keep_blank_values=True):
        k = key.lower()
        if k in _RETURN_TO_KEYS or "redirect" in k or "return" in k or k.endswith(("url", "uri")):
            return True
    return False


def _sent_to_login(page: Page) -> bool:
    """Whether the response sends you to a login page instead of the content.

    A redirect to a login URL is evidence on its own. A final URL that is a login page
    counts when you asked for something else, or when it says where to send you back.
    A crawler that requests /login itself got the page it asked for.
    """
    location = page.header("location")
    if 300 <= page.status < 400 and location and _LOGIN_PATH_RE.search(urlsplit(location).path):
        return True
    url = page.url
    if not (url and _LOGIN_PATH_RE.search(urlsplit(url).path)):
        return False
    requested = page.requested_url
    if requested and not _LOGIN_PATH_RE.search(urlsplit(requested).path):
        return True
    return _has_return_to(url)


def _has_more_text(html: str, limit: int) -> bool:
    """Whether the page's visible text nodes add up to more than `limit` characters.

    Counts straight from the HTML, skipping script, style and similar blocks, and stops
    as soon as the limit is passed: a real page gets there within a few nodes.
    """
    start = m.end() if (m := _CONTENT_START_RE.search(html)) else 0
    seen = 0
    for node in _TEXT_AFTER_TAG_RE.finditer(html, start):
        closing, tag, text = node.groups()
        if not closing and tag.lower() in _HIDDEN_TAGS:
            continue
        seen += len(text.strip())
        if seen > limit:
            return True
    return False


def is_app_shell(page: Page) -> bool:
    """A framework page with nothing to read until JavaScript runs, and no notice saying so.

    Cheapest decisive test first: a real page has text within its first few nodes, so
    counting settles most pages at once. Only pages that look empty are searched for
    framework markers, and only shells get the exact (slower) measurement.
    """
    if _has_more_text(page.raw, APP_SHELL_MAX_TEXT):
        return False
    if not any(marker in page.raw for marker in _APP_MARKERS):
        return False
    if _has_more_text(page.full_text, APP_SHELL_MAX_TEXT):
        return False
    title = page.title
    text = page.full_visible_text()
    if title and text.startswith(title):
        text = text[len(title) :]
    return len(text.strip()) <= APP_SHELL_MAX_TEXT


def check(page: Page) -> tuple[Kind, str] | None:
    """(kind, evidence) for a page that isn't what it claims, else None."""
    if 200 <= page.status < 300 and page.status not in (204, 205) and page.is_empty:
        return Kind.EMPTY, "heuristic:empty-body"

    if _sent_to_login(page):
        return Kind.LOGIN_WALL, "heuristic:login-url"

    if (
        asks_for_javascript(page.lowered, lowered=True)
        and len(page.visible_text) <= JS_SHELL_MAX_VISIBLE_CHARS
        and asks_for_javascript(page.visible_text)
        and len(page.full_visible_text()) <= JS_SHELL_MAX_VISIBLE_CHARS
    ):
        return Kind.JS_REQUIRED, "heuristic:javascript-shell"

    if 200 <= page.status < 300 and is_app_shell(page):
        return Kind.JS_REQUIRED, "heuristic:app-shell"

    if 200 <= page.status < 300:
        title = page.title
        if _DENIED_TITLE_RE.search(title):
            return Kind.BLOCKED, "heuristic:denied-title"
        if _NOT_FOUND_TITLE_RE.search(title):
            return Kind.SOFT_404, "heuristic:not-found-title"
    return None
