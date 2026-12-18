"""Save an HTTP response as a corpus fixture (`gotblocked capture`).

This is a development tool for building the test corpus. It is the only place in
the package that does network I/O; `inspect()` never fetches anything.

A fixture is two files:

    <corpus>/<vendor>/<category>/<name>.html        the scrubbed body
    <corpus>/<vendor>/<category>/<name>.meta.toml   source, kept headers, expected verdict

Scrubbing is best effort. It removes the obvious personal and per-request data
(IP addresses, emails, IDs, tokens, cookies) but a human still reviews every
fixture before it is committed.
"""

from __future__ import annotations

import datetime as dt
import gzip
import json
import re
import zlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from gotblocked import __version__
from gotblocked.engine import RETRYABLE_KINDS
from gotblocked.verdict import Kind

CATEGORIES = ("challenge", "healthy")
"""`challenge` holds pages that are not the real content; `healthy` holds real pages."""

KINDS = tuple(kind.value for kind in Kind)
"""Expected verdict kinds, as written in `.meta.toml`: the values of `Kind`."""

RETRYABLE_BY_DEFAULT = frozenset(kind.value for kind in RETRYABLE_KINDS)

DEFAULT_USER_AGENT = f"gotblocked-capture/{__version__} (+https://github.com/Amit-KC/gotblocked)"
MAX_BODY_BYTES = 5 * 1024 * 1024
FETCH_CLIENT = "gotblocked capture (python urllib)"

# Large pages are trimmed to their start and end. The engine scans the first ~64 KB;
# the end is kept too because vendor scripts are often loaded at the bottom of <body>.
TRIM_HEAD_CHARS = 64 * 1024
TRIM_TAIL_CHARS = 16 * 1024
TRIM_BOUNDARY_SLACK = 2 * 1024  # how far back/forward to look for a tag boundary
KEEP_TEXT_CONTEXT = 300  # characters kept on each side of a --keep-text match
KEEP_TEXT_MAX_SNIPPETS = 20

REDACTED = "REDACTED"
REDACTED_IPV4 = "192.0.2.1"  # TEST-NET-1, RFC 5737
REDACTED_IPV6 = "2001:db8::1"  # documentation prefix, RFC 3849
REDACTED_EMAIL = "user@example.com"

# Headers kept by default, values intact. Everything else is dropped unless asked
# for with --keep-header. Set-Cookie and Cookie are never kept.
KEEP_HEADERS = frozenset(
    {
        "cache-control",
        "cf-cache-status",
        "cf-mitigated",
        "content-language",
        "content-type",
        "location",
        "refresh",
        "retry-after",
        "server",
        "www-authenticate",
        "x-amzn-waf-action",
        "x-cache",
        "x-datadome",
        "x-frame-options",
        "x-powered-by",
        "x-robots-tag",
    }
)

# Headers whose presence is a useful signal but whose value is per-request or
# reveals the requester (edge location, request IDs). Kept with a redacted value.
REDACT_VALUE_HEADERS = frozenset(
    {
        "akamai-grn",
        "cf-ray",
        "server-timing",
        "x-amz-cf-id",
        "x-amz-cf-pop",
        "x-amzn-requestid",
        "x-datadome-cid",
        "x-iinfo",
        "x-request-id",
    }
)

NEVER_KEEP_HEADERS = frozenset({"cookie", "set-cookie", "set-cookie2", "authorization"})

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
_VENDOR_RE = re.compile(r"^[a-z0-9][a-z0-9_]*$")


class CaptureError(Exception):
    """A capture could not be made; the message is meant for the user."""


@dataclass(frozen=True)
class Response:
    url: str
    final_url: str
    status: int
    headers: list[tuple[str, str]]
    body: bytes
    truncated: bool = False


@dataclass
class ScrubReport:
    counts: dict[str, int] = field(default_factory=dict[str, int])

    def add(self, what: str, n: int) -> None:
        if n:
            self.counts[what] = self.counts.get(what, 0) + n

    def summary(self) -> str:
        if not self.counts:
            return "nothing redacted"
        return ", ".join(f"{n} {what}" for what, n in sorted(self.counts.items()))


@dataclass(frozen=True)
class Fixture:
    html: str
    meta: str
    report: ScrubReport
    warnings: list[str]


# --------------------------------------------------------------------------- fetch


def fetch(url: str, *, user_agent: str = DEFAULT_USER_AGENT, timeout: float = 30.0) -> Response:
    """Fetch `url` once. 4xx/5xx responses are returned, not raised."""
    _check_http_url(url)
    request = Request(
        ascii_url(url),
        headers={
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate",
        },
    )
    try:
        with urlopen(request, timeout=timeout) as resp:
            return _response(
                url,
                resp.url,
                resp.getcode(),
                resp.headers.items(),
                resp.read(MAX_BODY_BYTES + 1),
            )
    except HTTPError as err:
        with err:
            return _response(
                url, err.url, err.code, err.headers.items(), err.read(MAX_BODY_BYTES + 1)
            )
    except OSError as err:  # URLError, timeouts, connection resets
        raise CaptureError(f"could not fetch {url}: {err}") from err


def _response(
    url: str, final_url: str, status: int, headers: Iterable[tuple[str, str]], raw: bytes
) -> Response:
    header_list = list(headers)
    truncated = len(raw) > MAX_BODY_BYTES
    raw = raw[:MAX_BODY_BYTES]
    encoding = _header(header_list, "content-encoding")
    if encoding and not truncated:
        raw = _decompress(raw, encoding.strip().lower())
    return Response(url, final_url, status, header_list, raw, truncated)


def _decompress(raw: bytes, encoding: str) -> bytes:
    try:
        if encoding in ("gzip", "x-gzip"):
            return gzip.decompress(raw)
        if encoding == "deflate":
            try:
                return zlib.decompress(raw)
            except zlib.error:
                return zlib.decompress(raw, -zlib.MAX_WBITS)  # raw deflate, no zlib header
    except (OSError, EOFError, zlib.error) as err:
        raise CaptureError(f"could not decode {encoding} body: {err}") from err
    raise CaptureError(f"unsupported Content-Encoding: {encoding}")


def ascii_url(url: str) -> str:
    """The URL as an HTTP client must send it: non-ASCII characters percent-encoded and
    the hostname in IDNA form, as a browser does. urllib refuses anything else."""
    if url.isascii():
        return url
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError as err:
        raise CaptureError(f"invalid hostname in {url!r}: {err}") from err
    netloc = host + (f":{parts.port}" if parts.port else "")
    if parts.username:
        netloc = f"{quote(parts.username)}@{netloc}"
    safe = "/%:@!$&'()*+,;=-._~?"
    return urlunsplit(
        (parts.scheme, netloc, quote(parts.path, safe=safe), quote(parts.query, safe=safe), "")
    )


def _check_http_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise CaptureError(f"not an http(s) URL: {url}")


def _header(headers: Iterable[tuple[str, str]], name: str) -> str | None:
    for key, value in headers:
        if key.lower() == name:
            return value
    return None


# --------------------------------------------------------------------------- scrub

_IPV4_RE = re.compile(
    r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\d.])"
)
_H = r"[0-9A-Fa-f]{1,4}"
_IPV6_RE = re.compile(
    rf"(?<![\w:])(?:(?:{_H}:){{7}}{_H}|(?:{_H}:){{1,6}}:(?:{_H}:){{0,5}}{_H})(?![\w:])"
)
_EMAIL_RE = re.compile(
    r"(?<![\w.+-])[\w.+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.([A-Za-z]{2,}))\b"
)
_ASSET_SUFFIXES = frozenset(
    {"png", "jpg", "jpeg", "gif", "svg", "webp", "avif", "ico", "css", "js"}
)
_QUERY_VALUE_RE = re.compile(r"([?&](?:amp;)?[\w.\-\[\]]+=)([^&\"'\s<>#\\]{12,})")
_HEX_ID_RE = re.compile(r"(?<![0-9A-Za-z])[0-9a-fA-F]{16,}(?![0-9A-Za-z])")
_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{32,}(?![A-Za-z0-9_-])")
# Akamai reference numbers, e.g. 18.cf0ec417.1796990008.8772b1f, also entity-encoded.
_DOT = r"(?:\.|&#46;)"
_AKAMAI_REF_RE = re.compile(
    rf"(?<![\w.])\d{{1,3}}{_DOT}[0-9a-f]{{6,8}}{_DOT}\d{{10}}{_DOT}[0-9a-f]{{4,8}}(?![\w])"
)
# A quoted value that looks random: per-visitor IDs, cookies, keys (DataDome `cid`,
# AWS WAF `gokuProps`). URLs and paths are left alone.
_QUOTED_RE = re.compile(r"(['\"])([A-Za-z0-9+/=_~.\-]{16,})\1")
# Geolocation that sites embed from the requester's IP ("city":"...", "latitude":27.7).
_GEO_KEYS = (
    "city|country|country_?code|countryCode|country_?name|countryName|region|region_?code|"
    "regionCode|region_?name|regionName|latitude|longitude|lat|lng|lon|postal_?code|"
    "postalCode|zip|zip_?code|zipcode|time_?zone|timeZone|metro_?code"
)
_GEO_RE = re.compile(
    rf"""(?P<key>(?P<q>["']?)\b(?:{_GEO_KEYS})(?P=q)\s*:\s*)"""
    r"""(?:(?P<sq>["'])(?P<s>[^"'\n]{0,80})(?P=sq)|(?P<num>-?\d+(?:\.\d+)?)\b)"""
)


def _has_letter_and_digit(s: str) -> bool:
    return any(c.isdigit() for c in s) and any(c.isalpha() for c in s)


def _looks_random(s: str) -> bool:
    return (
        any(c.isdigit() for c in s)
        and any(c.isupper() for c in s)
        and any(c.islower() for c in s)
        and "://" not in s
        and not s.startswith(("/", ".", "#"))
    )


# Second-level labels under a two-letter country TLD: example.co.uk, example.com.np.
_SECOND_LEVEL_LABELS = frozenset({"ac", "co", "com", "edu", "gov", "net", "org"})


def brand_of(host: str) -> str | None:
    """The registrable name of `host`: www.amazon.in and amazon.com give "amazon"."""
    labels = host.lower().rstrip(".").split(".")
    if len(labels) >= 3 and labels[-2] in _SECOND_LEVEL_LABELS and len(labels[-1]) == 2:
        return labels[-3]
    return labels[-2] if len(labels) >= 2 else None


def scrub_text(
    text: str, report: ScrubReport | None = None, *, site_brands: Iterable[str] = ()
) -> str:
    """Redact IPs, emails, IDs and token-like values from `text`.

    Emails on a domain in `site_brands` are kept: a site's own support address (Amazon's
    api-services-support@amazon.com) is a marker, not personal data.
    """
    report = report if report is not None else ScrubReport()
    brands = frozenset(site_brands)

    text, n = _AKAMAI_REF_RE.subn(REDACTED, text)
    report.add("reference numbers", n)

    def quoted(m: re.Match[str]) -> str:
        if not _looks_random(m.group(2)):
            return m.group(0)
        report.add("quoted values", 1)
        return m.group(1) + REDACTED + m.group(1)

    text = _QUOTED_RE.sub(quoted, text)

    def geo(m: re.Match[str]) -> str:
        if m.group("num") is not None:
            if m.group("num") == "0":
                return m.group(0)
            report.add("location values", 1)
            return m.group("key") + "0"
        if m.group("s") in ("", REDACTED):
            return m.group(0)
        report.add("location values", 1)
        return m.group("key") + m.group("sq") + REDACTED + m.group("sq")

    text = _GEO_RE.sub(geo, text)

    text, n = _QUERY_VALUE_RE.subn(lambda m: m.group(1) + REDACTED, text)
    report.add("query values", n)

    text, n = _IPV4_RE.subn(REDACTED_IPV4, text)
    report.add("IPv4 addresses", n)

    text, n = _IPV6_RE.subn(REDACTED_IPV6, text)
    report.add("IPv6 addresses", n)

    def email(m: re.Match[str]) -> str:
        if m.group(2).lower() in _ASSET_SUFFIXES:  # logo@2x.png is not an email
            return m.group(0)
        if brand_of(m.group(1)) in brands:  # the site's own address
            return m.group(0)
        report.add("emails", 1)
        return REDACTED_EMAIL

    text = _EMAIL_RE.sub(email, text)
    text = _sub_if(_HEX_ID_RE, text, report, "hex IDs")
    text = _sub_if(_TOKEN_RE, text, report, "tokens")
    return text


def _sub_if(pattern: re.Pattern[str], text: str, report: ScrubReport, what: str) -> str:
    def repl(m: re.Match[str]) -> str:
        value = m.group(0)
        if not _has_letter_and_digit(value) or value == REDACTED:
            return value
        report.add(what, 1)
        return REDACTED

    return pattern.sub(repl, text)


def scrub_headers(
    headers: Iterable[tuple[str, str]], keep: Iterable[str] = ()
) -> list[tuple[str, str]]:
    """Keep the allowlisted headers, redacting per-request values.

    Names are lowercased, and a repeated header is merged into one comma-separated
    value (as HTTP defines), so each name appears once.
    """
    extra = {h.lower() for h in keep} - NEVER_KEEP_HEADERS
    kept: dict[str, list[str]] = {}
    for name, value in headers:
        key = name.lower()
        if key in NEVER_KEEP_HEADERS:
            continue
        if key in REDACT_VALUE_HEADERS:
            kept[key] = [REDACTED]
        elif key in KEEP_HEADERS or key in extra:
            kept.setdefault(key, []).append(scrub_text(value))
    return [(key, ", ".join(values)) for key, values in kept.items()]


# --------------------------------------------------------------------------- build


def decode_body(body: bytes, headers: Iterable[tuple[str, str]]) -> tuple[str, str]:
    """Decode `body` using the declared charset, falling back to UTF-8. Returns (text, charset)."""
    candidates: list[str] = []
    content_type = _header(headers, "content-type") or ""
    if m := re.search(r"charset=[\"']?([\w.:-]+)", content_type, re.I):
        candidates.append(m.group(1))
    if m := re.search(rb"<meta[^>]+charset=[\"']?([\w.:-]+)", body[:4096], re.I):
        candidates.append(m.group(1).decode("ascii", "replace"))
    candidates.append("utf-8")
    for charset in candidates:
        try:
            return body.decode(charset, errors="replace"), charset.lower()
        except LookupError:
            continue
    return body.decode("utf-8", errors="replace"), "utf-8"  # pragma: no cover


def trim_html(
    html: str,
    head: int = TRIM_HEAD_CHARS,
    tail: int = TRIM_TAIL_CHARS,
    keep: Iterable[str] = (),
) -> str:
    """Keep the first `head` and last `tail` characters.

    Matches of any `keep` string (case-insensitive) in the cut middle are kept too,
    with some context around each, so a marker deep in a large page survives.

    Cuts at a tag boundary when one is near the limit. Otherwise (inside a long
    inline script or JSON blob) cuts at the limit, so the kept size stays close to
    `head` + `tail`.
    """
    if len(html) <= head + tail:
        return html
    slack = min(TRIM_BOUNDARY_SLACK, head // 4, tail // 4)
    head_end = html.rfind(">", head - slack, head) + 1 or head
    tail_from = len(html) - tail
    tail_start = html.find("<", tail_from, tail_from + slack)
    if tail_start == -1:
        tail_start = tail_from
    spans = _keep_spans(html, head_end, tail_start, keep)
    parts = [html[:head_end]]
    cursor = head_end
    for start, end in [*spans, (tail_start, tail_start)]:
        parts.append(f"\n<!-- gotblocked: trimmed {start - cursor} characters -->\n")
        parts.append(html[start:end])
        cursor = end
    parts.append(html[tail_start:])
    return "".join(parts)


def _keep_spans(html: str, lo: int, hi: int, keep: Iterable[str]) -> list[tuple[int, int]]:
    """Merged (start, end) ranges around `keep` matches inside html[lo:hi]."""
    spans: list[tuple[int, int]] = []
    middle = html[lo:hi].lower()
    for text in keep:
        needle = text.lower()
        if not needle:
            continue
        at = middle.find(needle)
        while at != -1:
            start = max(lo, lo + at - KEEP_TEXT_CONTEXT)
            end = min(hi, lo + at + len(needle) + KEEP_TEXT_CONTEXT)
            spans.append((start, end))
            at = middle.find(needle, at + len(needle))
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged[:KEEP_TEXT_MAX_SNIPPETS]


def build_fixture(
    response: Response,
    *,
    vendor: str,
    category: str,
    kind: str | None = None,
    keep_headers: Iterable[str] = (),
    user_agent: str | None = None,
    client: str | None = None,
    trim: bool = True,
    keep_text: Iterable[str] = (),
    today: dt.date | None = None,
) -> Fixture:
    """Scrub `response` and render its `.html` and `.meta.toml` contents."""
    _check_vendor(vendor)
    if category not in CATEGORIES:
        raise CaptureError(f"category must be one of {', '.join(CATEGORIES)}, not {category!r}")
    if kind is None and category == "healthy":
        kind = "ok"
    if kind is not None:
        _check_kind(kind, category)

    report = ScrubReport()
    text, charset = decode_body(response.body, response.headers)
    hosts = (urlsplit(u).hostname for u in (response.url, response.final_url))
    brands = {b for h in hosts if h and (b := brand_of(h))}
    html = scrub_text(text, report, site_brands=brands)
    headers = scrub_headers(response.headers, keep_headers)

    warnings: list[str] = []
    if response.truncated:
        warnings.append(f"body was cut at {MAX_BODY_BYTES} bytes")
    if trim:
        trimmed = trim_html(html, keep=keep_text)
        if trimmed != html:
            warnings.append(f"trimmed from {len(html)} to {len(trimmed)} characters")
            html = trimmed

    meta = render_meta(
        url=scrub_text(response.url),
        final_url=scrub_text(response.final_url),
        status=response.status,
        charset=charset,
        user_agent=user_agent,
        client=client,
        headers=headers,
        vendor=vendor,
        category=category,
        kind=kind,
        today=today or dt.date.today(),
    )
    return Fixture(html=html, meta=meta, report=report, warnings=warnings)


def render_meta(
    *,
    url: str,
    final_url: str,
    status: int,
    charset: str,
    user_agent: str | None,
    client: str | None = None,
    headers: list[tuple[str, str]],
    vendor: str,
    category: str,
    kind: str | None,
    today: dt.date,
) -> str:
    expected_kind = kind or ""
    expected_vendor = "" if category == "healthy" or vendor == "generic" else vendor
    retryable = expected_kind in RETRYABLE_BY_DEFAULT

    lines = [
        "# gotblocked corpus fixture.",
        "# Review the .html for anything personal before committing, and fill in [expected].",
        "",
        "[source]",
        f"url = {_toml_str(url)}",
    ]
    if final_url != url:
        lines.append(f"final_url = {_toml_str(final_url)}")
    lines += [
        f"status = {status}",
        f"captured = {today.isoformat()}",
        f"original_charset = {_toml_str(charset)}",
    ]
    if client is not None:
        lines.append(f"client = {_toml_str(client)}")
    if user_agent is not None:
        lines.append(f"user_agent = {_toml_str(user_agent)}")
    lines += ["", "[headers]"]
    lines += [f"{_toml_str(name)} = {_toml_str(value)}" for name, value in headers]
    lines += [
        "",
        "[expected]",
        f"# kind: {', '.join(KINDS)}",
        f"kind = {_toml_str(expected_kind)}",
        '# vendor: "" when no vendor applies (healthy pages, generic cases)',
        f"vendor = {_toml_str(expected_vendor)}",
        f"retryable = {'true' if retryable else 'false'}",
        'notes = ""',
        "",
    ]
    return "\n".join(lines)


def _toml_str(value: str) -> str:
    # JSON string escapes are a subset of TOML basic-string escapes.
    return json.dumps(value, ensure_ascii=False)


def _check_vendor(vendor: str) -> None:
    if not _VENDOR_RE.match(vendor):
        raise CaptureError(f"vendor must be lowercase letters, digits or _, not {vendor!r}")


def _check_kind(kind: str, category: str) -> None:
    if kind not in KINDS:
        raise CaptureError(f"kind must be one of {', '.join(KINDS)}, not {kind!r}")
    if (category == "healthy") != (kind == "ok"):
        raise CaptureError(f"a {category} fixture can't have kind {kind!r}")


# --------------------------------------------------------------------------- write


def default_name(url: str, today: dt.date | None = None) -> str:
    host = (urlsplit(url).hostname or "page").removeprefix("www.")
    return f"{host}-{(today or dt.date.today()).strftime('%Y%m%d')}"


def write_fixture(
    fixture: Fixture,
    *,
    corpus: Path,
    vendor: str,
    category: str,
    name: str,
    force: bool = False,
) -> tuple[Path, Path]:
    """Write the fixture's two files. Refuses to overwrite unless `force`."""
    _check_vendor(vendor)
    if not _NAME_RE.match(name):
        raise CaptureError(f"name must be lowercase letters, digits, '.', '_' or '-', not {name!r}")
    folder = corpus / vendor / category
    html_path = folder / f"{name}.html"
    meta_path = folder / f"{name}.meta.toml"
    if not force:
        for path in (html_path, meta_path):
            if path.exists():
                raise CaptureError(f"{path} already exists (use --force to overwrite)")
    folder.mkdir(parents=True, exist_ok=True)
    html_path.write_text(fixture.html, encoding="utf-8", newline="")
    meta_path.write_text(fixture.meta, encoding="utf-8", newline="\n")
    return html_path, meta_path
