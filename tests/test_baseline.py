from __future__ import annotations

import httpx
import pytest

from gotblocked import Baseline, Confidence, Fingerprint, Kind, inspect, inspect_response

HEADER = (
    "<html><head><title>{title}</title></head>"
    "<body><nav><a href=/>Home</a><a href=/shop>Shop</a></nav>"
)
FOOTER = "<footer><p>Contact us, terms and privacy for Example Shop Ltd.</p></footer></body></html>"
SITE = "https://shop.example"


def page(title: str, main: str) -> str:
    return HEADER.format(title=title) + f"<main>{main}</main>" + FOOTER


def not_found(path: str) -> str:
    """A "not found" template that echoes the URL and keeps the site's normal title, like
    many real ones: nothing a single response could catch."""
    return page(
        "Example Shop",
        f"<h1>Sorry</h1><p>We could not find {path} on our site.</p>"
        "<p>Try the search box, browse our categories or go back to the homepage.</p>",
    )


def product(name: str) -> str:
    return page(
        f"{name} | Example Shop",
        f"<h1>{name}</h1><div class=gallery><img src=a.jpg><img src=b.jpg></div>"
        f"<p>{name} in three sizes, made from recycled cotton, ships in two days.</p>"
        "<ul><li>Size S</li><li>Size M</li><li>Size L</li></ul><button>Add to cart</button>",
    )


def fp(body: str, path: str, *, status: int = 200, final: str | None = None) -> Fingerprint:
    return Fingerprint.of(status, None, body, url=SITE + (final or path), requested_url=SITE + path)


TEMPLATE_SITE = Baseline(
    missing=(fp(not_found("/gotblocked-probe-1a2b"), "/gotblocked-probe-1a2b"),),
    real=(fp(product("Blue shirt"), "/p/blue-shirt"),),
)


def check(base: Baseline, body: str, path: str, *, final: str | None = None, status: int = 200):
    return inspect(
        status, None, body, url=SITE + (final or path), requested_url=SITE + path, baseline=base
    )


def test_made_up_url_on_a_template_site_is_a_soft_404() -> None:
    v = check(TEMPLATE_SITE, not_found("/old-collection/summer"), "/old-collection/summer")
    assert (v.kind, v.evidence, v.confidence) == (
        Kind.SOFT_404,
        ("baseline:looks-like-missing",),
        Confidence.HIGH,
    )


def test_real_pages_of_the_same_template_are_ok() -> None:
    assert check(TEMPLATE_SITE, product("Red socks"), "/p/red-socks").ok
    assert check(TEMPLATE_SITE, product("Blue shirt"), "/p/blue-shirt").ok  # a known real page


def test_without_a_baseline_the_soft_404_is_missed() -> None:
    assert inspect(200, None, not_found("/x"), url=SITE + "/x").ok


def test_app_shell_sites_are_not_judged() -> None:
    shell = (
        '<html><title>App</title><body><div id="root"></div>'
        "<script src=/a.js></script></body></html>"
    )
    base = Baseline(missing=(fp(shell, "/gotblocked-probe-9"),), real=(fp(shell, "/about"),))
    assert not base.informative
    v = check(base, shell, "/some/page")
    assert "baseline" not in " ".join(v.evidence)


def test_baseline_needs_a_real_page_to_judge_content() -> None:
    base = Baseline(missing=(fp(not_found("/gotblocked-probe-1"), "/gotblocked-probe-1"),))
    assert not base.informative
    assert check(base, not_found("/gone"), "/gone").ok


def test_redirected_home_like_the_missing_url() -> None:
    home = page("Example Shop", "<h1>Welcome</h1><p>New arrivals every week.</p>")
    base = Baseline(missing=(fp(home, "/gotblocked-probe-2", final="/"),))
    v = check(base, home, "/discontinued-item", final="/")
    assert (v.kind, v.evidence, v.confidence) == (
        Kind.SOFT_404,
        ("baseline:redirected-like-missing",),
        Confidence.LOW,
    )
    assert check(base, home, "/").ok  # the homepage itself


def test_redirected_to_the_same_landing_page() -> None:
    landing = page("Example Shop", "<h1>Shop in English</h1>")
    base = Baseline(missing=(fp(landing, "/gotblocked-probe-5", final="/en-us"),))
    assert check(base, landing, "/old/item", final="/en-us/").kind is Kind.SOFT_404
    assert check(base, landing, "/en-us").ok  # asked for the landing page itself
    assert check(base, product("Hat"), "/hat", final="/en-us/p/hat").ok  # elsewhere


def test_site_wide_gates_are_not_soft_404s() -> None:
    # Every URL, real or not, goes to a region picker: that's not a missing page.
    picker = page("Choose your country", "<ul><li>US</li><li>UK</li></ul>")
    base = Baseline(
        missing=(fp(picker, "/gotblocked-probe-7", final="/intl"),),
        real=(fp(picker, "/deals", final="/intl"),),
    )
    v = check(base, picker, "/products/tv", final="/intl")
    assert "baseline:redirected-like-missing" not in v.evidence


def test_a_redirected_homepage_is_not_a_gate() -> None:
    # "/" -> "/en-us" is ordinary; made-up URLs landing on /en-us are still missing.
    landing = page("Example Shop", "<h1>Shop in English</h1>")
    base = Baseline(
        missing=(fp(landing, "/gotblocked-probe-8", final="/en-us"),),
        real=(fp(landing, "/", final="/en-us"),),
    )
    assert check(base, landing, "/old/item", final="/en-us").kind is Kind.SOFT_404


def test_login_redirects_stay_login_walls() -> None:
    login = page("Sign in", "<form><input name=user><input name=pass></form>")
    base = Baseline(missing=(fp(login, "/gotblocked-probe-6", final="/login"),))
    v = check(base, login, "/orders", final="/login")
    assert v.kind is Kind.LOGIN_WALL


def test_homepage_served_in_place_of_missing_pages() -> None:
    home = page("Example Shop", "<h1>Welcome</h1><p>New arrivals every week, free returns.</p>")
    base = Baseline(
        missing=(fp(home, "/gotblocked-probe-3"),), real=(fp(product("Hat"), "/p/hat"),)
    )
    assert base.informative
    assert check(base, home, "/old-page").kind is Kind.SOFT_404
    assert check(base, home, "/").ok


def test_status_and_rules_come_first() -> None:
    assert check(TEMPLATE_SITE, not_found("/x"), "/x", status=404).kind is Kind.GONE


def test_learn_from_response_objects() -> None:
    def resp(path: str, body: str) -> httpx.Response:
        return httpx.Response(200, text=body, request=httpx.Request("GET", SITE + path))

    base = Baseline.learn(
        missing=[resp("/gotblocked-probe-4", not_found("/gotblocked-probe-4"))],
        real=[resp("/p/blue-shirt", product("Blue shirt"))],
    )
    assert base.informative
    v = inspect_response(resp("/sale/2019", not_found("/sale/2019")), baseline=base)
    assert v.kind is Kind.SOFT_404


@pytest.mark.parametrize("probe", ["/gotblocked-probe-1a2b", "/a-very-different-made-up-path/42"])
def test_url_echo_is_ignored(probe: str) -> None:
    a = fp(not_found(probe), probe)
    b = fp(not_found("/somewhere/else"), "/somewhere/else")
    assert a.looks_like(b)


# ----------------------------------------------------------------- JSON APIs
# Replies modelled on real public APIs answering 200 for an ID that doesn't exist.

API = "https://api.example"


def reply(status: int, body: str, path: str) -> Fingerprint:
    return Fingerprint.of(
        status, {"Content-Type": "application/json"}, body, url=API + path, requested_url=API + path
    )


def check_json(base: Baseline, body: str, path: str, *, expect: str | None = None):
    return inspect(
        200,
        {"Content-Type": "application/json"},
        body,
        url=API + path,
        requested_url=API + path,
        baseline=base,
        expect=expect,  # type: ignore[arg-type]
    )


HN_ITEM = (
    '{"by":"dhouston","descendants":71,"id":8863,"kids":[9224,8917],"score":104,'
    '"title":"My YC app: Dropbox","type":"story"}'
)
HN_OTHER = (
    '{"by":"pg","descendants":3,"id":121003,"kids":[121016],"score":25,'
    '"title":"Ask HN: ...","type":"story"}'
)
ITUNES_REAL = (
    '{"resultCount":1,"results":[{"wrapperType":"artist","artistName":"Jack Johnson",'
    '"artistId":909253}]}'
)
ITUNES_OTHER = (
    '{"resultCount":1,"results":[{"wrapperType":"artist","artistName":"Coldplay",'
    '"artistId":471744}]}'
)
ITUNES_MISSING = '{\n "resultCount":0,\n "results": []\n}'
OFF_REAL = (
    '{"code":"0737628064502","product":{"_id":"0737628064502","product_name":"Rice Noodles"},'
    '"status":1,"status_verbose":"product found"}'
)
OFF_OTHER = (
    '{"code":"3017620422003","product":{"_id":"3017620422003","product_name":"Nutella"},'
    '"status":1,"status_verbose":"product found"}'
)
OFF_MISSING = '{"code":"00000017","status":0,"status_verbose":"no code or invalid code"}'


@pytest.mark.parametrize(
    ("missing", "real", "other_missing", "other_real"),
    [
        ("null", HN_ITEM, "null", HN_OTHER),  # Hacker News item API
        (ITUNES_MISSING, ITUNES_REAL, ITUNES_MISSING, ITUNES_OTHER),  # iTunes lookup
        ("{}", '{"metadata":{"identifier":"nasa"},"files":[{"name":"a.jpg"}]}', "{}",
         '{"metadata":{"identifier":"apollo"},"files":[{"name":"b.jpg"}]}'),  # archive.org
        (OFF_MISSING, OFF_REAL, OFF_MISSING.replace("00000017", "00000099"), OFF_OTHER),  # OFF
    ],
)  # fmt: skip
def test_api_soft_404s(missing: str, real: str, other_missing: str, other_real: str) -> None:
    base = Baseline(missing=(reply(200, missing, "/item/0"),), real=(reply(200, real, "/item/1"),))
    assert base.informative
    v = check_json(base, other_missing, "/item/999", expect="json")
    assert (v.kind, v.evidence) == (Kind.SOFT_404, ("baseline:looks-like-missing",))
    assert check_json(base, other_real, "/item/2", expect="json").ok
    assert check_json(base, other_real, "/item/2").ok  # content-type alone marks it JSON


def test_api_whose_real_reply_looks_missing_is_not_judged() -> None:
    # e.g. an API that now needs a key: every ID gets the same error
    error = '{"success":false,"data":null,"errors":[{"message":"API key required"}]}'
    base = Baseline(
        missing=(reply(200, error, "/alpha/zz"),), real=(reply(200, error, "/alpha/np"),)
    )
    assert not base.informative
    assert check_json(base, error, "/alpha/fr").ok


def test_empty_search_results_are_not_missing_when_the_sample_says_so() -> None:
    # Searches can legitimately return nothing: a baseline whose real sample is an empty
    # result stays silent, so use item endpoints (by ID or slug), not searches.
    empty = '{"total":0,"items":[]}'
    base = Baseline(
        missing=(reply(200, empty, "/search?q=zzzz"),), real=(reply(200, empty, "/search?q=x"),)
    )
    assert check_json(base, empty, "/search?q=y").ok


def test_json_shape_ignores_content_but_keeps_status() -> None:
    from gotblocked.baseline import json_shape

    assert json_shape({"id": 1, "title": "a"}) == json_shape({"id": 2, "title": "b"})
    assert json_shape({"status": 0}) != json_shape({"status": 1})
    assert json_shape({"results": []}) != json_shape({"results": [{"id": 1}]})
    assert json_shape({"resultCount": 0}) != json_shape({"resultCount": 3})
    assert json_shape({"resultCount": 3}) == json_shape({"resultCount": 7})
    assert json_shape({"code": "00000017"}) == json_shape({"code": "00000099"})  # an ID
    assert json_shape({"error": "not_found"}) != json_shape({"error": "rate_limited"})
    assert json_shape(None) == frozenset({"$:null"})
