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
