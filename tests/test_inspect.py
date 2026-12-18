import datetime as dt
import subprocess
import sys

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


def test_strip_invisible_with_characters_that_grow_when_lowercased() -> None:
    # "\u0130".lower() is two characters. Positions in a str.lower() copy then point past
    # the end of the original, which made an unclosed block loop forever.
    raw = "\u0130" * 200 + "<p>visible</p><SCRIPT>never closed"
    code = (
        "import sys; from gotblocked.page import strip_invisible; "
        f"sys.stdout.buffer.write(strip_invisible({raw!r}).encode())"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, timeout=20, check=True
    ).stdout.decode("utf-8", "replace")
    assert "visible" in out
    assert "never closed" not in out
    assert strip_invisible("\u0130<b>x</b><style>a{}</style>y").split() == ["\u0130<b>x</b>", "y"]


def test_inspect_finishes_on_such_pages() -> None:
    body = "<title>Ist</title>" + "\u0130stanbul " * 3000 + "<script>never closed"
    code = f"from gotblocked import inspect; print(inspect(200, None, {body!r}).kind)"
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=20, check=True)
    assert proc.stdout.strip() == b"ok"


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


@pytest.mark.parametrize(
    "shell",
    [
        '<html><head><title>Duolingo</title></head><body><div id="root"></div></body></html>',
        '<html><head><title>App</title><script type="module" src="/a.js"></script></head>'
        "<body><div id=app></div></body></html>",
        '<html ng-app="x"><title>Shop</title><body><div ng-controller="c"></div></body></html>',
        '<html><title>Route</title><body><div id="__next"><main class="app"></main></div>'
        '<script id="__NEXT_DATA__" type="application/json">{"props": {}}</script></body></html>',
    ],
)
def test_silent_app_shells(shell: str) -> None:
    v = inspect(200, None, shell)
    assert (v.kind, v.evidence, v.confidence) == (
        Kind.JS_REQUIRED,
        ("heuristic:app-shell",),
        Confidence.LOW,
    )


@pytest.mark.parametrize(
    "page",
    [
        # server-rendered app: same mount point, but the content is in the HTML
        '<html><title>Shop</title><body><div id="__next"><h1>Blue shoes</h1>'
        + "<p>Real words about shoes.</p>" * 20
        + "</div></body></html>",
        # little text but no framework: an image page, a link page
        "<html><title>Gallery</title><body><img src=a.jpg><img src=b.jpg></body></html>",
        "<html><title>Example Domain</title><body><p>Short page.</p></body></html>",
    ],
)
def test_not_app_shells(page: str) -> None:
    assert inspect(200, None, page).ok


def test_app_shell_with_comparisons_in_its_script() -> None:
    # script code full of "<" must not be counted as readable text
    script = "<script>for(var i=0;i<n;i++){if(a<b){x=y}}/* <b>not text</b> */</script>"
    shell = (
        f'<html><title>Shop</title><body><div id="root"></div>{script}'
        "<!-- <p>a comment, not text either, however long it is</p> --></body></html>"
    )
    assert inspect(200, None, shell).kind is Kind.JS_REQUIRED


def test_app_shell_only_on_success() -> None:
    shell = '<html><title>X</title><body><div id="root"></div></body></html>'
    assert inspect(404, None, shell).kind is Kind.GONE


SIGN_IN_FORM = (
    "<form method=post><label>Email</label><input type=email name=user>"
    "<label>Password</label><input type='password' name=pass><button>Sign in</button></form>"
)


def sign_in_page(title: str) -> str:
    return (
        f"<html><title>{title}</title><body><nav>Home Shop Help</nav>{SIGN_IN_FORM}</body></html>"
    )


@pytest.mark.parametrize(
    "title",
    [
        "Sign In | Example Shop",
        "Forum \u2022 Anmelden",
        "\u7528\u6237\u767b\u5f55",
        "Login Required",
    ],
)
def test_sign_in_form_instead_of_the_content(title: str) -> None:
    v = inspect(200, None, sign_in_page(title), url="https://shop.example/orders/123")
    assert (v.kind, v.evidence, v.confidence) == (
        Kind.LOGIN_WALL,
        ("heuristic:sign-in-form",),
        Confidence.LOW,
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://shop.example/login",
        "https://shop.example/wp-login.php",
        "https://shop.example/sign_in",
    ],
)
def test_a_login_page_you_asked_for_is_the_page(url: str) -> None:
    assert inspect(200, None, sign_in_page("Sign In | Example Shop"), url=url).ok


def test_login_files_with_a_return_address_are_login_walls() -> None:
    url = "https://forum.example/phpBB/login.php?redirect=posting.php"
    v = inspect(200, None, sign_in_page("Log in"), url=url)
    assert (v.kind, v.evidence) == (Kind.LOGIN_WALL, ("heuristic:login-url",))


def test_pages_with_a_login_box_are_not_login_walls() -> None:
    article = "<p>" + "Real article text about birds and their songs. " * 120 + "</p>"
    # a normal page with a login box in its header
    header_box = f"<html><title>Birds of Nepal</title><body>{SIGN_IN_FORM}{article}</body></html>"
    assert inspect(200, None, header_box, url="https://birds.example/nepal").ok
    # a login widget heading isn't enough: the title must say sign in
    widget = f"<html><title>News</title><body><h1>Log in</h1>{SIGN_IN_FORM}</body></html>"
    assert inspect(200, None, widget, url="https://news.example/item").ok
    # a long article about signing in
    title = "<title>How to log in to your bank</title>"
    guide = f"<html>{title}<body>{SIGN_IN_FORM}{article}</body></html>"
    assert inspect(200, None, guide, url="https://help.example/banking").ok
    # no password field
    no_form = "<html><title>Sign in</title><body><a href=/sso>Continue with SSO</a></body></html>"
    assert inspect(200, None, no_form, url="https://app.example/dashboard").ok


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
