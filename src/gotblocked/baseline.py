"""Per-site baselines: tell a site's "not found" page from its real pages.

One response can't reveal a soft-404: a made-up URL that answers 200 with a normal-
looking page. Comparing it with what the same site sends for a URL that surely doesn't
exist can. Build a baseline from responses you already have, then pass it to inspect():

    missing = client.get("https://shop.example/gotblocked-probe-7f3k")   # can't exist
    real = client.get("https://shop.example/about")                      # known to exist
    base = Baseline.learn(missing=[missing], real=[real])

    v = inspect_response(resp, baseline=base)   # soft_404 if it looks like `missing`

gotblocked still never fetches anything: you choose and fetch the reference pages.

A baseline only judges when its real pages look different from its missing page. On
sites that answer every URL with the same app shell, a missing page also looks like a
real one, and the baseline stays silent instead of calling every page missing.
"""

from __future__ import annotations

import json
import re
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from typing import cast
from urllib.parse import urlsplit

from gotblocked.adapters import response_page
from gotblocked.heuristics import is_login_url
from gotblocked.page import BodyLike, HeadersLike, Page
from gotblocked.verdict import Confidence, Kind

TEXT_SIMILARITY = 0.85
"""Share of word shingles two pages must have in common to be the same page."""
TAG_SIMILARITY = 0.85
"""Share of tag-structure shingles two pages must have in common."""
_MAX_TAGS = 4000

_WORD_RE = re.compile(r"\w+")
_TAG_NAME_RE = re.compile(r"<([a-zA-Z][\w:-]*)")
_URL_TOKEN_RE = re.compile(r"[A-Za-z0-9]{3,}")


def _is_root(url: str | None) -> bool:
    return url is not None and urlsplit(url).path in ("", "/")


def _place(url: str | None) -> str | None:
    """Host and path: where a request ended up, ignoring scheme, query and a final slash."""
    if url is None:
        return None
    parts = urlsplit(url)
    return f"{(parts.hostname or '').removeprefix('www.')}{parts.path.rstrip('/') or '/'}"


def _shingles(items: list[str], n: int) -> frozenset[int]:
    if len(items) < n:
        return frozenset({zlib.crc32(" ".join(items).encode())}) if items else frozenset()
    return frozenset(
        zlib.crc32(" ".join(items[i : i + n]).encode()) for i in range(len(items) - n + 1)
    )


def _similarity(a: frozenset[int] | frozenset[str], b: frozenset[int] | frozenset[str]) -> float:
    union = len(a | b)
    return len(a & b) / union if union else 1.0


JSON_SIMILARITY = 0.9
"""Share of shape entries two JSON replies must have in common to be the same reply."""
_MAX_SHAPE = 400
_STATUS_KEYS = ("status", "code", "error", "success", "ok", "message", "msg", "result", "state")
_COUNT_KEYS = ("count", "total", "hits", "size", "length", "found")
_DIGIT_RE = re.compile(r"\d")


def json_shape(value: object) -> frozenset[str]:
    """What a JSON reply looks like, without its content.

    Key paths and value types, whether lists and objects are empty, null, true/false,
    the values of status-like fields ("status": 0, "error": "not_found") and whether
    count-like fields are zero. Titles, IDs and other content are left out, so two
    replies for different real items have the same shape, and a "no" looks different.
    """
    out: set[str] = set()

    def walk(v: object, path: str, key: str, depth: int) -> None:
        if len(out) >= _MAX_SHAPE or depth > 4:
            return
        k = key.lower()
        if v is None:
            out.add(f"{path}:null")
        elif isinstance(v, bool):
            out.add(f"{path}:{str(v).lower()}")
        elif isinstance(v, int | float):
            out.add(f"{path}:num")
            if any(h in k for h in _COUNT_KEYS):
                out.add(f"{path}={'0' if v == 0 else '>0'}")
            elif any(h in k for h in _STATUS_KEYS):
                out.add(f"{path}={v}")
        elif isinstance(v, str):
            out.add(f"{path}:str")
            # A status word, not an identifier: "code": "00000017" is a barcode, and
            # "Product 99999 not found" echoes the ID asked for.
            if any(h in k for h in _STATUS_KEYS) and len(v) <= 60 and not _DIGIT_RE.search(v):
                out.add(f"{path}={v.strip().lower()}")
        elif isinstance(v, list):
            items = cast(list[object], v)
            out.add(f"{path}:{'[]' if not items else '[n]'}")
            if items:
                walk(items[0], f"{path}[]", key, depth + 1)
        elif isinstance(v, dict):
            fields = cast(dict[str, object], v)
            if not fields:
                out.add(f"{path}:{{}}")
            for name, child in list(fields.items())[:100]:
                walk(child, f"{path}.{name}", str(name), depth + 1)

    walk(value, "$", "", 0)
    return frozenset(out)


def _json_value(page: Page) -> tuple[bool, object]:
    """(is JSON, parsed value) for a page whose body is a JSON document."""
    text = page.full_text.strip()
    if page.starts_like_html or not (page.is_json or text in ("null", "true", "false")):
        return False, None
    try:
        return True, json.loads(text)
    except ValueError:
        return False, None


@dataclass(frozen=True, slots=True)
class Fingerprint:
    """What a page looks like, minus anything that depends on the URL asked for."""

    status: int
    url: str | None
    requested_url: str | None
    title: str
    words: frozenset[int]
    tags: frozenset[int]
    shape: frozenset[str] | None = None
    """The JSON shape, when the body is a JSON document (see json_shape)."""

    @classmethod
    def of_page(cls, page: Page) -> Fingerprint:
        is_json, value = _json_value(page)
        if is_json:
            return cls(
                status=page.status,
                url=page.url,
                requested_url=page.requested_url or page.url,
                title="",
                words=frozenset(),
                tags=frozenset(),
                shape=json_shape(value),
            )
        # Words from the URL are removed: "Sorry, /blue-shoes was not found" must look
        # the same for every made-up URL.
        echoed: set[str] = set()
        for url in (page.url, page.requested_url):
            if url:
                echoed.update(t.lower() for t in _URL_TOKEN_RE.findall(urlsplit(url).path))
        words = [w for w in _WORD_RE.findall(page.full_visible_text().lower()) if w not in echoed]
        title = " ".join(w for w in _WORD_RE.findall(page.title.lower()) if w not in echoed)
        tags = [t.lower() for t in _TAG_NAME_RE.findall(page.full_text)[:_MAX_TAGS]]
        return cls(
            status=page.status,
            url=page.url,
            requested_url=page.requested_url or page.url,
            title=title,
            words=_shingles(words, 3),
            tags=_shingles(tags, 4),
        )

    @classmethod
    def of(
        cls,
        status: int,
        headers: HeadersLike = None,
        body: BodyLike = None,
        *,
        url: str | None = None,
        requested_url: str | None = None,
    ) -> Fingerprint:
        return cls.of_page(Page(status, headers, body, url, requested_url))

    @property
    def landed_on(self) -> str | None:
        """Where a redirect took this request, or None when it wasn't redirected."""
        landed = _place(self.url)
        return landed if landed != _place(self.requested_url) else None

    def looks_like(self, other: Fingerprint) -> bool:
        """Same page: same structure, and the same text or the same title. For JSON
        replies: the same shape."""
        if self.shape is not None or other.shape is not None:
            return (
                self.shape is not None
                and other.shape is not None
                and _similarity(self.shape, other.shape) >= JSON_SIMILARITY
            )
        if _similarity(self.tags, other.tags) < TAG_SIMILARITY:
            return False
        same_title = bool(self.title) and self.title == other.title
        return same_title or _similarity(self.words, other.words) >= TEXT_SIMILARITY


@dataclass(frozen=True, slots=True)
class Baseline:
    """How one site answers a URL that doesn't exist, and (ideally) one that does."""

    missing: tuple[Fingerprint, ...]
    real: tuple[Fingerprint, ...] = ()

    @classmethod
    def learn(cls, *, missing: Iterable[object], real: Iterable[object] = ()) -> Baseline:
        """From response objects (httpx, requests, aiohttp with the body read, Scrapy)."""
        return cls(
            missing=tuple(Fingerprint.of_page(response_page(r)) for r in missing),
            real=tuple(Fingerprint.of_page(response_page(r)) for r in real),
        )

    @property
    def informative(self) -> bool:
        """Whether real pages look different from missing ones, so judging is safe."""
        if not self.missing or not self.real:
            return False
        return not any(r.looks_like(m) for r in self.real for m in self.missing)

    def check(self, page: Page) -> tuple[Kind, str, Confidence] | None:
        """(kind, evidence, confidence) when `page` is this site's "missing" page."""
        if not (200 <= page.status < 300) or not self.missing:
            return None
        requested = page.requested_url or page.url
        if requested is None or _is_root(requested):
            return None  # the root is never a made-up URL
        if any(r.requested_url == requested for r in self.real):
            return None  # a page you said is real

        # Sent where the URL that doesn't exist was sent: the homepage, a locale landing
        # page, another product's page. Not when a real inner page was sent there too:
        # then it's a site-wide gate (a region or country picker), not a missing page.
        # (The homepage being redirected proves nothing: "/" -> "/en-us" is normal.)
        # Login redirects are left to the login check.
        landed = _place(page.url)
        if (
            landed != _place(requested)
            and not is_login_url(page.url)
            and any(m.landed_on == landed for m in self.missing)
            and not any(r.landed_on == landed and not _is_root(r.requested_url) for r in self.real)
        ):
            return Kind.SOFT_404, "baseline:redirected-like-missing", Confidence.LOW

        if not self.informative:
            return None
        fingerprint = Fingerprint.of_page(page)
        if any(fingerprint.looks_like(m) for m in self.missing):
            return Kind.SOFT_404, "baseline:looks-like-missing", Confidence.HIGH
        return None
