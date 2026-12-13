"""Layer 3: generic checks for pages no rule names. Low confidence only.

They run on success and redirect statuses, after the rules. Precision over recall:
calling a healthy page blocked is worse than missing a block.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from gotblocked.page import Page
from gotblocked.verdict import Kind

JS_SHELL_MAX_VISIBLE_CHARS = 600
"""A page that asks for JavaScript is only a shell if there's almost nothing else to read."""

_JS_PHRASE_RE = re.compile(
    r"(?:enable|turn on|activate)\s+javascript"
    r"|javascript\s+(?:is|must be)\s+(?:required|enabled|disabled|turned off)"
    r"|(?:requires|need|needs)\s+javascript",
    re.I,
)
_LOGIN_PATH_RE = re.compile(
    r"/(?:log-?in|sign-?in|signin|login|auth/login|accounts/login|session/new|sso)(?:/|$)", re.I
)
_DENIED_TITLE_RE = re.compile(r"^\s*(?:access denied|forbidden|403 forbidden)\b", re.I)
_NOT_FOUND_TITLE_RE = re.compile(
    r"^\s*(?:error\s*)?(?:404\b|(?:the\s+)?page\s+(?:was\s+)?not\s+found|not\s+found\b)", re.I
)


def asks_for_javascript(text: str) -> bool:
    """Whether `text` asks the reader to enable JavaScript.

    Finds the literal word first: running the phrase regex over a whole 64 KB page
    is about 6 ms, the literal search microseconds.
    """
    lowered = text.lower()
    at = lowered.find("javascript")
    while at != -1:
        if _JS_PHRASE_RE.search(lowered, max(0, at - 20), at + 40):
            return True
        at = lowered.find("javascript", at + len("javascript"))
    return False


def check(page: Page) -> tuple[Kind, str] | None:
    """(kind, evidence) for a page that isn't what it claims, else None."""
    if 200 <= page.status < 300 and page.status not in (204, 205) and page.is_empty:
        return Kind.EMPTY, "heuristic:empty-body"

    for target in (page.url, page.header("location")):
        if target and _LOGIN_PATH_RE.search(urlsplit(target).path):
            return Kind.LOGIN_WALL, "heuristic:login-url"

    if (
        asks_for_javascript(page.raw)
        and len(page.visible_text) <= JS_SHELL_MAX_VISIBLE_CHARS
        and asks_for_javascript(page.visible_text)
    ):
        return Kind.JS_REQUIRED, "heuristic:javascript-shell"

    if 200 <= page.status < 300:
        title = page.title
        if _DENIED_TITLE_RE.search(title):
            return Kind.BLOCKED, "heuristic:denied-title"
        if _NOT_FOUND_TITLE_RE.search(title):
            return Kind.SOFT_404, "heuristic:not-found-title"
    return None
