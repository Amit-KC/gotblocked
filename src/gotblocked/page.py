"""Normalize a response into what the checks look at."""

from __future__ import annotations

import html
import re
from collections.abc import Iterable, Mapping
from typing import cast

SCAN_CHARS = 64 * 1024
"""Only the start of the body is scanned: block pages are small and put their markers early."""

HeadersLike = Mapping[str, str] | Iterable[tuple[str, str]] | None
BodyLike = str | bytes | None

_CHARSET_RE = re.compile(r"charset=[\"']?([\w.:-]+)", re.I)
_META_CHARSET_RE = re.compile(rb"<meta[^>]+charset=[\"']?([\w.:-]+)", re.I)
_TITLE_RE = re.compile(r"<title\b[^>]*>(.*?)</title\s*>", re.I | re.S)
_TITLE_BYTES_RE = re.compile(rb"<title\b[^>]*>(.*?)</title\s*>", re.I | re.S)
_TAG_RE = re.compile(r"<[^>]*>")
_SPACE_RE = re.compile(r"\s+")
_NUMERIC_REF_RE = re.compile(r"&#(?:[xX]([0-9a-fA-F]{1,6})|([0-9]{1,7}));")


def _numeric_ref(m: re.Match[str]) -> str:
    code = int(m.group(1), 16) if m.group(1) else int(m.group(2))
    try:
        return chr(code)
    except (ValueError, OverflowError):
        return m.group(0)


_INVISIBLE_BLOCKS = {
    "<script": "</script",
    "<style": "</style",
    "<template": "</template",
    "<svg": "</svg",
    "<!--": "-->",
}


_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def ascii_lower(text: str) -> str:
    """A lowercase copy whose positions are valid in `text`.

    str.lower() can lengthen text ("\u0130".lower() is two characters), which shifts
    every position after it. Lowering never shortens text, so equal lengths mean the
    positions line up. Only otherwise fall back to lowering A-Z alone: str.translate
    keeps the length but is ~30x slower on non-ASCII text.
    """
    lowered = text.lower()
    return lowered if len(lowered) == len(text) else text.translate(_ASCII_LOWER)


def strip_invisible(raw: str, lowered: str | None = None) -> str:
    """Remove script, style, template, svg and comment blocks.

    A plain string scan: about twice as fast as the equivalent regex on large pages.
    An unclosed block runs to the end of the text.
    """
    if lowered is None:
        lowered = ascii_lower(raw)  # same length as raw: its positions index raw too
    upcoming = {opener: lowered.find(opener) for opener in _INVISIBLE_BLOCKS}
    parts: list[str] = []
    pos = 0
    while live := [(at, opener) for opener, at in upcoming.items() if at != -1]:
        start, opener = min(live)
        end = lowered.find(_INVISIBLE_BLOCKS[opener], start + len(opener))
        if end == -1:
            end = len(raw)
        elif opener == "<!--":
            end += len("-->")
        else:
            gt = lowered.find(">", end)
            end = len(raw) if gt == -1 else gt + 1
        parts += (raw[pos:start], " ")
        pos = max(end, start + len(opener))  # always move forward
        for name, at in upcoming.items():
            if at != -1 and at < pos:
                upcoming[name] = lowered.find(name, pos)
    parts.append(raw[pos:])
    return "".join(parts)


def decode_numeric_refs(text: str) -> str:
    """Decode &#46; and &#x2e; style references only.

    Block pages encode their markers this way (Akamai: errors&#46;edgesuite&#46;net).
    Named entities (&amp;) are left alone: decoding every one of them on a large
    page costs more than the whole rest of inspect().
    """
    return _NUMERIC_REF_RE.sub(_numeric_ref, text) if "&#" in text else text


def normalize_headers(headers: HeadersLike) -> dict[str, str]:
    """Lowercase names; a repeated header becomes one comma-separated value."""
    if headers is None:
        return {}
    pairs: Iterable[tuple[str, str]] = (
        cast(Mapping[str, str], headers).items() if isinstance(headers, Mapping) else headers
    )
    out: dict[str, str] = {}
    for name, value in pairs:
        key = str(name).lower()
        out[key] = f"{out[key]}, {value}" if key in out else str(value)
    return out


class Page:
    """One response, decoded once. Expensive parts (title, visible text) are lazy."""

    __slots__ = (
        "_body",
        "_full",
        "_lowered",
        "_stripped",
        "_title",
        "_visible",
        "headers",
        "raw",
        "requested_url",
        "status",
        "text",
        "url",
    )

    def __init__(
        self,
        status: int,
        headers: HeadersLike,
        body: BodyLike,
        url: str | None,
        requested_url: str | None = None,
    ) -> None:
        self.status = status
        self.headers = normalize_headers(headers)
        self.url = url
        self.requested_url = requested_url
        self._body: str | bytes = body or ""
        self.raw = self._decode_window()
        """The first SCAN_CHARS of the body, as received."""
        self.text = decode_numeric_refs(self.raw)
        """`raw` with numeric character references decoded: rules match against this."""
        self._title: str | None = None
        self._visible: str | None = None
        self._lowered: str | None = None
        self._full: str | None = None
        self._stripped: str | None = None

    def _decode_window(self) -> str:
        body = self._body
        if isinstance(body, str):
            return body[:SCAN_CHARS]
        window = body[:SCAN_CHARS]
        for charset in self._charsets(window):
            try:
                return window.decode(charset, errors="replace")
            except LookupError:
                continue
        return window.decode("utf-8", errors="replace")  # pragma: no cover

    def _charsets(self, window: bytes) -> list[str]:
        found: list[str] = []
        if m := _CHARSET_RE.search(self.headers.get("content-type", "")):
            found.append(m.group(1))
        if m := _META_CHARSET_RE.search(window[:2048]):
            found.append(m.group(1).decode("ascii", "replace"))
        found.append("utf-8")
        return found

    @property
    def is_empty(self) -> bool:
        return not self.raw.strip() and len(self._body) <= SCAN_CHARS

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").lower()

    @property
    def is_json(self) -> bool:
        if "json" in self.content_type:
            return True
        return self.raw.lstrip()[:1] in ("{", "[")

    @property
    def starts_like_html(self) -> bool:
        return self.raw.lstrip()[:1] == "<"

    @property
    def title(self) -> str:
        """The page `<title>`, unescaped and whitespace-collapsed ("" if none)."""
        if self._title is None:
            self._title = self._find_title()
        return self._title

    def _find_title(self) -> str:
        m = _TITLE_RE.search(self.raw)
        if m:
            found = m.group(1)
        elif len(self._body) > SCAN_CHARS:  # a page with a huge <head>
            body = self._body
            if isinstance(body, str):
                mm = _TITLE_RE.search(body)
                found = mm.group(1) if mm else ""
            else:
                mb = _TITLE_BYTES_RE.search(body)
                found = mb.group(1).decode("utf-8", "replace") if mb else ""
        else:
            found = ""
        return _SPACE_RE.sub(" ", html.unescape(found)).strip()

    @property
    def lowered(self) -> str:
        """`raw` lowercased, with positions that are valid in `raw`. Computed once."""
        if self._lowered is None:
            self._lowered = ascii_lower(self.raw)
        return self._lowered

    @property
    def stripped(self) -> str:
        """`raw` without script, style, template, svg and comment blocks. Computed once."""
        if self._stripped is None:
            self._stripped = strip_invisible(self.raw, self.lowered)
        return self._stripped

    @property
    def visible_text(self) -> str:
        """Roughly what a person would read: no scripts, styles, tags or comments."""
        if self._visible is None:
            stripped = _TAG_RE.sub(" ", self.stripped)
            self._visible = _SPACE_RE.sub(" ", html.unescape(stripped)).strip()
        return self._visible

    def full_visible_text(self) -> str:
        """`visible_text` over the whole body, not just the scan window.

        Slower on large pages: only for checks that are already almost decided, such
        as "this page asks for JavaScript; is there really nothing else to read?". A
        page with a huge <head> can have all its text after the window.
        """
        if len(self._body) <= SCAN_CHARS:
            return self.visible_text
        stripped = _TAG_RE.sub(" ", strip_invisible(self.full_text))
        return _SPACE_RE.sub(" ", html.unescape(stripped)).strip()

    @property
    def full_text(self) -> str:
        """The whole body decoded, not just the scan window. Computed once."""
        body = self._body
        if len(body) <= SCAN_CHARS:
            return self.raw
        if self._full is None:
            if isinstance(body, str):
                self._full = body
            else:
                self._full = body.decode("utf-8", errors="replace")
                for charset in self._charsets(body[:SCAN_CHARS]):
                    try:
                        self._full = body.decode(charset, errors="replace")
                        break
                    except LookupError:
                        continue
        return self._full

    def header(self, name: str) -> str | None:
        return self.headers.get(name)
