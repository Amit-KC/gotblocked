import datetime as dt

import pytest

from gotblocked import Confidence, Kind, Verdict, inspect
from gotblocked.heuristics import asks_for_javascript
from gotblocked.page import Page, decode_numeric_refs, normalize_headers, strip_invisible
from gotblocked.status import parse_retry_after, status_kind

AKAMAI_DENIED = (
    "<HTML><HEAD><TITLE>Access Denied</TITLE></HEAD><BODY><H1>Access Denied</H1>"
    'You don\'t have permission to access "http&#58;&#47;&#47;shop&#46;example&#47;" on '
    "this server.<P>Reference&#32;&#35;18&#46;0&#46;0&#46;0 "
    "<P>https&#58;&#47;&#47;errors&#46;edgesuite&#46;net&#47;18</P></BODY></HTML>"
)
HEALTHY = "<html><head><title>Blue shoes - Shop</title></head><body>" + "<p>Shoes.</p>" * 200


# ----------------------------------------------------------------- inputs


def test_headers_accept_dicts_pairs_and_none() -> None:
    assert normalize_headers(None) == {}
    assert normalize_headers({"Content-Type": "text/html"}) == {"content-type": "text/html"}
    assert normalize_headers([("Vary", "a"), ("vary", "b")]) == {"vary": "a, b"}


def test_body_accepts_str_bytes_and_none() -> None:
    assert inspect(200, None, HEALTHY).ok
    assert inspect(200, None, HEALTHY.encode()).ok
    assert inspect(200, None, None).kind is Kind.EMPTY


def test_bytes_body_uses_declared_charset() -> None:
    body = "<title>Café</title>".encode("latin-1")
    page = Page(200, {"Content-Type": "text/html; charset=ISO-8859-1"}, body, None)
    assert page.title == "Café"


def test_title_found_beyond_scan_window() -> None:
    body = "<html><head>" + "<meta x>" * 10_000 + "<title>Late</title>"
    assert Page(200, None, body, None).title == "Late"
    assert Page(200, None, body.encode(), None).title == "Late"


def test_numeric_refs_are_decoded_for_rules() -> None:
    assert decode_numeric_refs("errors&#46;edgesuite&#x2e;net &amp; &#99999999;") == (
        "errors.edgesuite.net &amp; &#99999999;"
    )


def test_strip_invisible() -> None:
    html = "a<script>x</script>b<STYLE>y</STYLE>c<!-- z -->d<svg><path/></svg>e<script>unclosed"
    assert strip_invisible(html).split() == ["a", "b", "c", "d", "e"]


# ----------------------------------------------------------------- status layer


def test_retry_after_seconds_and_dates() -> None:
    now = dt.datetime(2026, 12, 13, 12, 0, tzinfo=dt.UTC)
    assert parse_retry_after("120") == 120.0
    assert parse_retry_after("-5") == 0.0
    assert parse_retry_after("Sun, 13 Dec 2026 12:01:30 GMT", now) == 90.0
    assert parse_retry_after("Sun, 13 Dec 2026 11:00:00 GMT", now) == 0.0
    assert parse_retry_after("soon") is None
    assert parse_retry_after(None) is None


@pytest.mark.parametrize(
    ("status", "retry_after", "expected"),
    [
        (200, False, None),
        (302, False, None),
        (404, False, (Kind.GONE, False)),
        (410, False, (Kind.GONE, False)),
        (429, False, (Kind.RATE_LIMITED, True)),
        (503, False, (Kind.ERROR, True)),
        (503, True, (Kind.RATE_LIMITED, True)),
        (408, False, (Kind.ERROR, True)),
        (401, False, (Kind.LOGIN_WALL, False)),
        (403, False, (Kind.BLOCKED, False)),
        (500, False, (Kind.ERROR, True)),
        (400, False, (Kind.ERROR, False)),
        (444, False, (Kind.ERROR, False)),
    ],
)
def test_status_kind(status: int, retry_after: bool, expected: tuple[Kind, bool] | None) -> None:
    assert status_kind(status, has_retry_after=retry_after) == expected


def test_status_verdict_carries_retry_after() -> None:
    v = inspect(429, {"Retry-After": "30"}, "")
    assert (v.kind, v.retryable, v.retry_after, v.evidence) == (
        Kind.RATE_LIMITED,
        True,
        30.0,
        ("status:429",),
    )


# ----------------------------------------------------------------- rules win over status


def test_vendor_page_beats_status() -> None:
    v = inspect(403, None, AKAMAI_DENIED)  # body only, as from a saved page
    assert (v.kind, v.vendor, v.confidence) == (Kind.BLOCKED, "akamai", Confidence.HIGH)
    assert v.evidence == ("rule:akamai-access-denied",)


def test_one_moment_please_needs_both_markers() -> None:
    challenge = (
        "<title>One moment, please...</title><div id=text>One moment, please...</div>"
        "<p>Please wait while your request is being verified...</p>"
    )
    v = inspect(200, None, challenge)
    assert (v.kind, v.evidence) == (Kind.CHALLENGE, ("rule:one-moment-please",))
    article = "<title>One moment, please: a short story</title>" + "<p>Words.</p>" * 50
    assert inspect(200, None, article).ok
    about = "<title>How bot checks work</title><p>It says your request is being verified.</p>"
    assert inspect(200, None, about + "<p>More.</p>" * 50).ok


def test_vendor_presence_alone_is_not_a_challenge() -> None:
    body = HEALTHY + '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
    v = inspect(200, {"Server": "cloudflare", "cf-ray": "x"}, body)
    assert v.ok


# ----------------------------------------------------------------- expect="json"


def test_json_bodies_are_never_block_pages() -> None:
    body = '{"ret": ["FAIL_SYS_TOKEN_EMPTY"], "note": "x5secdata captcha"}'
    assert inspect(200, {"Content-Type": "application/json"}, body).ok
    assert inspect(200, None, body, expect="json").ok


def test_html_where_json_was_expected() -> None:
    v = inspect(403, {"Content-Type": "application/json"}, AKAMAI_DENIED, expect="json")
    assert (v.kind, v.vendor) == (Kind.BLOCKED, "akamai")
    v = inspect(200, None, HEALTHY, expect="json")
    assert (v.kind, v.retryable, v.confidence) == (Kind.BLOCKED, True, Confidence.LOW)
    assert v.evidence == ("expect:json-got-html",)


def test_json_status_still_counts() -> None:
    assert inspect(429, None, '{"error": "slow down"}', expect="json").kind is Kind.RATE_LIMITED


def test_bad_expect() -> None:
    with pytest.raises(ValueError, match="expect"):
        inspect(200, None, "", expect="xml")  # type: ignore[arg-type]


# ----------------------------------------------------------------- heuristics


def test_login_redirects() -> None:
    v = inspect(200, None, HEALTHY, url="https://app.example/login?next=%2Fx")
    assert (v.kind, v.confidence) == (Kind.LOGIN_WALL, Confidence.LOW)
    v = inspect(302, {"Location": "/accounts/login/"}, "")
    assert v.kind is Kind.LOGIN_WALL
    assert inspect(200, None, HEALTHY, url="https://blog.example/loginless-design").ok


def test_login_page_requested_directly_is_the_page() -> None:
    assert inspect(200, None, HEALTHY, url="https://shop.example/login/").ok
    assert inspect(200, None, HEALTHY, url="https://shop.example/signin?lang=en").ok
    for query in ("next=%2Forders", "redirect_uri=x", "returnUrl=%2F", "destination=node/1"):
        v = inspect(200, None, HEALTHY, url=f"https://shop.example/login?{query}")
        assert v.kind is Kind.LOGIN_WALL, query


def test_redirect_from_content_to_login() -> None:
    v = inspect(
        200,
        None,
        HEALTHY,
        url="https://shop.example/login",
        requested_url="https://shop.example/orders",
    )
    assert v.kind is Kind.LOGIN_WALL
    same = "https://shop.example/login"
    assert inspect(200, None, HEALTHY, url=same, requested_url=same).ok


def test_location_only_counts_on_a_redirect() -> None:
    assert inspect(200, {"Location": "/login"}, HEALTHY).ok
    assert inspect(303, {"Location": "https://sso.example/login"}, "").kind is Kind.LOGIN_WALL


def test_javascript_shell_looks_past_the_scan_window() -> None:
    notice = "<noscript>Please enable JavaScript.</noscript>"
    # The notice is early, but the content comes after the 64 KB window.
    head = "<html><body>" + notice + "<script>" + "x" * 70_000 + "</script>"
    real_page = head + "<p>Real words here.</p>" * 100 + "</body></html>"
    assert inspect(200, None, real_page).ok
    assert inspect(200, None, real_page.encode()).ok
    # A real shell with a huge inline script after its notice is still a shell.
    shell = "<html><body>" + notice + "<script>" + "x" * 70_000 + "</script></body></html>"
    assert inspect(200, None, shell).kind is Kind.JS_REQUIRED


def test_empty_body() -> None:
    v = inspect(200, None, "  \n ")
    assert (v.kind, v.retryable) == (Kind.EMPTY, True)
    assert inspect(204, None, "").ok


def test_javascript_shell_needs_both_the_phrase_and_no_content() -> None:
    shell = "<title>App</title><noscript>Please enable JavaScript to continue.</noscript>"
    assert inspect(200, None, shell).kind is Kind.JS_REQUIRED
    rich = "<noscript>Please enable JavaScript.</noscript>" + "<p>Real words here.</p>" * 100
    assert inspect(200, None, rich).ok
    assert not asks_for_javascript('<a href="javascript:void(0)">menu</a>')


@pytest.mark.parametrize(
    ("title", "kind"),
    [
        ("Access Denied", Kind.BLOCKED),
        ("403 Forbidden", Kind.BLOCKED),
        ("Page Not Found - Apple", Kind.SOFT_404),
        ("404 | Product Not Found | Foot Locker", Kind.SOFT_404),
        ("Error 404", Kind.SOFT_404),
        ("Lost and Not Found: a novel", Kind.OK),
        ("Buy ACs Online in Big Billion Days Sale", Kind.OK),
        ("Access to great deals", Kind.OK),
    ],
)
def test_titles_on_success_status(title: str, kind: Kind) -> None:
    v = inspect(200, None, f"<title>{title}</title>" + "<p>text</p>" * 50)
    assert v.kind is kind
    if kind is not Kind.OK:
        assert v.confidence is Confidence.LOW


def test_titles_dont_override_status() -> None:
    assert inspect(404, None, "<title>Access Denied</title>").kind is Kind.GONE


# ----------------------------------------------------------------- verdict


def test_verdict_is_frozen_and_has_ok() -> None:
    v = inspect(200, None, HEALTHY)
    assert isinstance(v, Verdict)
    assert v.ok
    assert (v.vendor, v.retryable, v.retry_after) == (None, False, None)
    with pytest.raises(AttributeError):
        v.kind = Kind.GONE  # type: ignore[misc]
