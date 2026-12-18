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
_NEXT_TAG_RE = re.compile(r"<(!--|/?[a-zA-Z][\w:-]*)")
_HIDDEN_TAGS = frozenset({"script", "style", "template", "svg", "title"})
"""Blocks whose text isn't read: the same ones `visible_text` leaves out, so the quick
count and the exact measurement agree on what counts."""
_BLOCK_END_RE = {tag: re.compile(rf"</{tag}\s*>", re.I) for tag in _HIDDEN_TAGS}
_CONTENT_START_RE = re.compile(r"</title\s*>|<body\b|</head\s*>", re.I)

_JS_PHRASE_RE = re.compile(
    r"(?:enable|turn on|activate)\s+javascript"
    r"|javascript\s+(?:is|must be)\s+(?:required|enabled|disabled|turned off)"
    r"|(?:requires|need|needs)\s+javascript",
    re.I,
)
_LOGIN_PATH_RE = re.compile(
    r"/(?:wp-)?(?:log[-_]?in|sign[-_]?in|log[-_]?on|sign[-_]?on|auth/login|accounts/login"
    r"|session/new|sso)(?:[._-][\w.-]*)?(?:/|$)",
    re.I,
)
"""A login page's path: /login, /signin, /sign_in, and files like login.php, wp-login.php
or login_form.jsp."""

SIGN_IN_MAX_TEXT = 3000
"""Readable characters a sign-in page may have (menus and footers included). Measured on
Common Crawl: every page under it with a password field and a sign-in title was a sign-in
page; above it, articles about signing in start to appear."""
_PASSWORD_INPUT_RE = re.compile(r"<input\b[^>]*\btype\s*=\s*[\"']?password", re.I)
_SIGN_IN_TITLE_RE = re.compile(
    r"(?<![a-z])(?:sign[ -]?in|log[ -]?in|login|log[ -]?on|member login|anmelden|einloggen"
    r"|connexion|se connecter|iniciar sesi[oó]n|acceder|entrar|accedi|inloggen|logga in"
    r"|zaloguj|σύνδεση|войти|вход|авторизация|giriş)(?![a-z])"
    r"|ログイン|登录|登入|로그인",
    re.I,
)
"""Sign-in wording, in the languages seen most. Word boundaries don't work around CJK
scripts, so those are matched as plain strings."""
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
    """Whether the page's readable text adds up to more than `limit` characters.

    Walks the tags in order, jumping over script, style, template, svg and title blocks
    and comments as whole blocks (script code often contains "<", so looking only at
    the text after each tag would count code as text). Stops as soon as the limit is
    passed: a real page gets there within a few text nodes.
    """
    start = m.end() if (m := _CONTENT_START_RE.search(html)) else 0
    seen = 0
    pos = start
    while (tag := _NEXT_TAG_RE.search(html, pos)) is not None:
        seen += len(html[pos : tag.start()].strip())
        if seen > limit:
            return True
        token = tag.group(1)
        if token == "!--":
            close = html.find("-->", tag.end())
            pos = len(html) if close == -1 else close + 3
            continue
        gt = html.find(">", tag.end())
        if gt == -1:
            return seen > limit
        name = token.lower()
        if name in _HIDDEN_TAGS:
            block_end = _BLOCK_END_RE[name].search(html, gt + 1)
            pos = len(html) if block_end is None else block_end.end()
        else:
            pos = gt + 1
    seen += len(html[pos:].strip())
    return seen > limit


def is_sign_in_wall(page: Page) -> bool:
    """A sign-in form served at the URL you asked for, instead of the content.

    A password field alone means nothing: about 8% of pages have one in a header or a
    modal. It takes sign-in wording in the <title> (a heading isn't enough: login
    widgets have their own) and little else to read. A login page you asked for
    directly is the page you asked for, so login URLs are left to the URL check.
    """
    if not 200 <= page.status < 300 or "password" not in page.lowered:
        return False
    if not _SIGN_IN_TITLE_RE.search(page.title) or is_login_url(page.url):
        return False
    if not (_PASSWORD_INPUT_RE.search(page.raw) or _PASSWORD_INPUT_RE.search(page.full_text)):
        return False
    return len(page.full_visible_text()) <= SIGN_IN_MAX_TEXT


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

    if is_sign_in_wall(page):
        return Kind.LOGIN_WALL, "heuristic:sign-in-form"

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
