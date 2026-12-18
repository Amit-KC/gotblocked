import datetime as dt
import gzip
import tomllib
from pathlib import Path

import pytest

from gotblocked.capture import (
    REDACTED,
    REDACTED_EMAIL,
    REDACTED_IPV4,
    REDACTED_IPV6,
    CaptureError,
    Response,
    ScrubReport,
    _response,  # pyright: ignore[reportPrivateUsage]
    ascii_url,
    brand_of,
    build_fixture,
    decode_body,
    default_name,
    fetch,
    scrub_headers,
    scrub_text,
    trim_html,
    write_fixture,
)
from gotblocked.cli import main

TODAY = dt.date(2026, 12, 11)


# ----------------------------------------------------------------- scrub_text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Your IP: 203.0.113.77", f"Your IP: {REDACTED_IPV4}"),
        ("ip=8.8.8.8;", f"ip={REDACTED_IPV4};"),
        ("2a02:c7c:1234:5678:9abc:def0:1234:5678", REDACTED_IPV6),
        ("addr fe80::1ff:fe23:4567:890a end", f"addr {REDACTED_IPV6} end"),
        ("mail me@person.dev now", f"mail {REDACTED_EMAIL} now"),
        ("Ray ID: <code>8a1b2c3d4e5f6a7b</code>", f"Ray ID: <code>{REDACTED}</code>"),
        (
            "/cdn-cgi/challenge-platform/h/b?ray=8a1b2c3d4e5f6a7b&t=MTczMzg2NDAwMC4wMDAwMDA=",
            f"/cdn-cgi/challenge-platform/h/b?ray={REDACTED}&t={REDACTED}",
        ),
        ("token: 'eyJhbGciOiJIUzI1NiJ9abcdefghijklmnop123'", f"token: '{REDACTED}'"),
        # DataDome per-visitor values, shorter than the generic token rule
        (
            "var dd={'cid':'AHrlqAAAAAMA7fNW8CNj_TsAGyJAUQ==','host':'geo.captcha-delivery.com'}",
            f"var dd={{'cid':'{REDACTED}','host':'geo.captcha-delivery.com'}}",
        ),
        # AWS WAF keys contain / and +
        ('"key":"AQIDAHjcYu/GjX+QlghicBgQ/7bFaQZ+m5FKCMDnO+vTbNg96AG"', f'"key":"{REDACTED}"'),
        # Akamai reference numbers, plain and entity-encoded
        ("Reference #18.cf0ec417.1796990008.8772b1f", f"Reference #{REDACTED}"),
        ("&#35;18&#46;cf0ec417&#46;1796990008&#46;8772b1f <P>", f"&#35;{REDACTED} <P>"),
        ("Incident Number: 0.67f63717.1796990009.a5c2445<", f"Incident Number: {REDACTED}<"),
        # geolocation sites embed from the requester's IP
        (
            '{"country_code":"NP","city":"Kathmandu","latitude":27.7108,"longitude":-85.3}',
            f'{{"country_code":"{REDACTED}","city":"{REDACTED}","latitude":0,"longitude":0}}',
        ),
        (
            "geo = {city: 'Pokhara', timeZone: 'Asia/Kathmandu'}",
            f"geo = {{city: '{REDACTED}', timeZone: '{REDACTED}'}}",
        ),
    ],
)
def test_scrub_redacts(text: str, expected: str) -> None:
    assert scrub_text(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "<title>Just a moment...</title>",
        "/cdn-cgi/challenge-platform/",
        "_____tmd_____ x5secdata nocaptcha nc_iconfont punish-component",
        "version 1.2.3 and 10.0",  # not four octets
        "1.2.3.4.5",  # dotted version, not an IP
        "at 12:30:45 today",  # a time, not IPv6
        "a::before { color: #ff00aa }",  # CSS
        "std::vector",
        "logo@2x.png and icon@3x.webp",  # retina assets, not emails
        "?v=1.2.3&lang=en",  # short query values are kept
        "deadbeefdeadbeefdeadbeef",  # hex without digits isn't an ID
        "this-is-a-very-long-css-class-name-without-any-digits",
        "'https://ct.captcha-delivery.com/c.js'",  # quoted URLs are kept
        '"/WAFfailoverassets/Style2Main.css"',  # quoted paths are kept
        "'challenge-platform'",
        # code between two quoted strings is not a quoted value
        'p.get("tracer"),m="api-",v=m+"ixn-";function b(t,r,n,o){x("tracer")}',
        '"country": "", "lat": 0',  # empty / zero location values
        '"Just a moment..."',
    ],
)
def test_scrub_keeps(text: str) -> None:
    assert scrub_text(text) == text


def test_scrub_reports_counts() -> None:
    report = ScrubReport()
    scrub_text("1.1.1.1 and 2.2.2.2, me@person.dev", report)
    assert report.counts == {"IPv4 addresses": 2, "emails": 1}
    assert report.summary() == "2 IPv4 addresses, 1 emails"
    assert ScrubReport().summary() == "nothing redacted"


@pytest.mark.parametrize(
    ("host", "brand"),
    [
        ("www.amazon.in", "amazon"),
        ("amazon.com", "amazon"),
        ("www.shop.com.np", "shop"),
        ("shop.example.co.uk", "example"),
        ("www.co.com", "co"),
        ("localhost", None),
    ],
)
def test_brand_of(host: str, brand: str | None) -> None:
    assert brand_of(host) == brand


def test_scrub_keeps_the_sites_own_emails() -> None:
    text = "contact api-services-support@amazon.com or me@person.dev"
    assert scrub_text(text, site_brands={"amazon"}) == (
        f"contact api-services-support@amazon.com or {REDACTED_EMAIL}"
    )
    assert scrub_text(text) == f"contact {REDACTED_EMAIL} or {REDACTED_EMAIL}"


def test_build_keeps_site_email_across_country_domains() -> None:
    body = b"<!-- automated access: api-services-support@amazon.com --> me@person.dev"
    fx = build_fixture(
        _resp(
            url="https://www.amazon.in/s?k=x", final_url="https://www.amazon.in/s?k=x", body=body
        ),
        vendor="generic",
        category="challenge",
        today=TODAY,
    )
    assert "api-services-support@amazon.com" in fx.html
    assert "me@person.dev" not in fx.html


# ----------------------------------------------------------------- headers


def test_scrub_headers() -> None:
    headers = [
        ("Content-Type", "text/html; charset=UTF-8"),
        ("Server", "cloudflare"),
        ("CF-RAY", "8a1b2c3d4e5f6a7b-AMS"),
        ("cf-mitigated", "challenge"),
        ("Set-Cookie", "__cf_bm=secret; path=/"),
        ("X-Custom", "keep me"),
        ("X-Other", "drop me"),
        ("Date", "Thu, 11 Dec 2026 10:00:00 GMT"),
    ]
    assert scrub_headers(headers, keep=["x-custom", "Set-Cookie"]) == [
        ("content-type", "text/html; charset=UTF-8"),
        ("server", "cloudflare"),
        ("cf-ray", REDACTED),
        ("cf-mitigated", "challenge"),
        ("x-custom", "keep me"),
    ]


def test_scrub_headers_merges_repeats_into_valid_toml() -> None:
    headers = [
        ("Server-Timing", "cdn-cache; desc=MISS"),
        ("server-timing", "edge; dur=1"),
        ("Cache-Control", "max-age=0"),
        ("cache-control", "no-cache"),
    ]
    assert scrub_headers(headers) == [
        ("server-timing", REDACTED),
        ("cache-control", "max-age=0, no-cache"),
    ]
    fx = build_fixture(_resp(headers=headers), vendor="x", category="challenge", today=TODAY)
    assert tomllib.loads(fx.meta)["headers"]["cache-control"] == "max-age=0, no-cache"


# ----------------------------------------------------------------- decode


def test_decode_uses_header_charset() -> None:
    text, charset = decode_body(
        "caf\u00e9".encode("latin-1"), [("Content-Type", "text/html; charset=ISO-8859-1")]
    )
    assert (text, charset) == ("caf\u00e9", "iso-8859-1")


def test_decode_uses_meta_charset_then_utf8() -> None:
    body = b'<meta charset="windows-1252">\x93hi\x94'
    assert decode_body(body, [])[0].endswith("\u201chi\u201d")
    assert decode_body("\u00fc".encode(), []) == ("\u00fc", "utf-8")
    assert decode_body(b"x", [("content-type", "text/html; charset=bogus")]) == ("x", "utf-8")


def test_response_decompresses_gzip() -> None:
    resp = _response(
        "http://a", "http://a", 200, [("Content-Encoding", "gzip")], gzip.compress(b"hi")
    )
    assert resp.body == b"hi"


# ----------------------------------------------------------------- build


def _resp(**kw: object) -> Response:
    base: dict[str, object] = {
        "url": "https://shop.example/item?id=12345&session=abcdef1234567890",
        "final_url": "https://shop.example/item?id=12345&session=abcdef1234567890",
        "status": 403,
        "headers": [("Content-Type", "text/html"), ("cf-ray", "8a1b2c3d4e5f6a7b-AMS")],
        "body": b"<title>Just a moment...</title> Your IP 203.0.113.9",
    }
    base.update(kw)
    return Response(**base)  # type: ignore[arg-type]


def test_build_challenge_fixture() -> None:
    fx = build_fixture(
        _resp(), vendor="cloudflare", category="challenge", kind="challenge", today=TODAY
    )
    assert "203.0.113.9" not in fx.html
    assert "Just a moment" in fx.html
    meta = tomllib.loads(fx.meta)
    assert meta["source"] == {
        "url": f"https://shop.example/item?id=12345&session={REDACTED}",
        "status": 403,
        "captured": TODAY,
        "original_charset": "utf-8",
    }
    assert meta["headers"] == {"content-type": "text/html", "cf-ray": REDACTED}
    assert meta["expected"] == {
        "kind": "challenge",
        "vendor": "cloudflare",
        "retryable": True,
        "notes": "",
    }


def test_build_healthy_defaults_to_ok_without_vendor() -> None:
    fx = build_fixture(_resp(status=200), vendor="cloudflare", category="healthy", today=TODAY)
    expected = tomllib.loads(fx.meta)["expected"]
    assert expected["kind"] == "ok"
    assert expected["vendor"] == ""
    assert expected["retryable"] is False


def test_build_leaves_kind_blank_for_challenge() -> None:
    fx = build_fixture(_resp(), vendor="generic", category="challenge", today=TODAY)
    expected = tomllib.loads(fx.meta)["expected"]
    assert expected["kind"] == ""
    assert expected["vendor"] == ""


def test_build_records_redirect_and_warnings() -> None:
    fx = build_fixture(
        _resp(final_url="https://shop.example/blocked", body=b"x" * 300_000, truncated=True),
        vendor="akamai",
        category="challenge",
        today=TODAY,
    )
    assert tomllib.loads(fx.meta)["source"]["final_url"] == "https://shop.example/blocked"
    assert len(fx.warnings) == 2


@pytest.mark.parametrize(
    ("kw", "message"),
    [
        ({"vendor": "Cloud Flare", "category": "challenge"}, "vendor"),
        ({"vendor": "x", "category": "blocked"}, "category"),
        ({"vendor": "x", "category": "challenge", "kind": "nope"}, "kind"),
        ({"vendor": "x", "category": "healthy", "kind": "challenge"}, "can't have kind"),
        ({"vendor": "x", "category": "challenge", "kind": "ok"}, "can't have kind"),
    ],
)
def test_build_rejects_bad_input(kw: dict[str, str], message: str) -> None:
    with pytest.raises(CaptureError, match=message):
        build_fixture(_resp(), **kw)  # type: ignore[arg-type]


def test_meta_escapes_strings() -> None:
    fx = build_fixture(
        _resp(headers=[("Server", 'we "quote"\\ and\nnewline')]),
        vendor="x",
        category="challenge",
        today=TODAY,
    )
    assert tomllib.loads(fx.meta)["headers"]["server"] == 'we "quote"\\ and\nnewline'


def test_build_accepts_blocked_kind_as_not_retryable() -> None:
    fx = build_fixture(_resp(), vendor="akamai", category="challenge", kind="blocked", today=TODAY)
    assert tomllib.loads(fx.meta)["expected"]["retryable"] is False


def test_build_trims_large_pages_unless_asked_not_to() -> None:
    body = b"<html>" + b"<p>x</p>" * 20_000 + b"<script src=vendor.js></script></html>"
    trimmed = build_fixture(_resp(body=body), vendor="x", category="challenge", today=TODAY)
    assert len(trimmed.html) < 90_000
    assert trimmed.html.endswith("<script src=vendor.js></script></html>")
    assert any("trimmed" in w for w in trimmed.warnings)
    whole = build_fixture(
        _resp(body=body), vendor="x", category="challenge", trim=False, today=TODAY
    )
    assert len(whole.html) == len(body)


# ----------------------------------------------------------------- trim


def test_trim_keeps_full_head_when_page_is_one_big_blob() -> None:
    # Flipkart: a little HTML, then a huge inline JSON blob with no '>' in it
    html = "<html><script>" + '{"k":"v",' * 20_000 + "}</script></html>"
    out = trim_html(html)
    assert len(out) > 75_000  # not cut back to the last '>' near the start


def test_trim_keeps_text_around_markers_in_the_middle() -> None:
    html = "<p>" + "a" * 200_000 + "loginCaptchaSetting" + "b" * 200_000 + "</p>"
    out = trim_html(html, keep=["captcha", "absent"])
    assert "loginCaptchaSetting" in out
    assert out.count("gotblocked: trimmed") == 2
    assert len(out) < 90_000
    assert "loginCaptcha" not in trim_html(html)


def test_trim_merges_overlapping_keep_snippets() -> None:
    html = "x" * 100_000 + "captcha captcha" + "y" * 100_000
    assert trim_html(html, keep=["captcha"]).count("gotblocked: trimmed") == 2


def test_trim_cuts_at_tag_boundaries() -> None:
    html = "<a>" + "<b>yy</b>" * 100 + "<c>"
    out = trim_html(html, head=40, tail=20)
    head, marker, tail = out.split("\n")
    assert head.endswith(">")
    assert tail.startswith("<")
    assert marker.startswith("<!-- gotblocked: trimmed ")
    assert trim_html("<p>short</p>", head=40, tail=20) == "<p>short</p>"


# ----------------------------------------------------------------- write


def test_write_and_refuse_overwrite(tmp_path: Path) -> None:
    fx = build_fixture(_resp(), vendor="cloudflare", category="challenge", today=TODAY)
    html, meta = write_fixture(
        fx, corpus=tmp_path, vendor="cloudflare", category="challenge", name="a"
    )
    assert html == tmp_path / "cloudflare" / "challenge" / "a.html"
    assert meta.read_text(encoding="utf-8") == fx.meta
    with pytest.raises(CaptureError, match="already exists"):
        write_fixture(fx, corpus=tmp_path, vendor="cloudflare", category="challenge", name="a")
    write_fixture(
        fx, corpus=tmp_path, vendor="cloudflare", category="challenge", name="a", force=True
    )
    with pytest.raises(CaptureError, match="name"):
        write_fixture(fx, corpus=tmp_path, vendor="cloudflare", category="challenge", name="../x")


def test_default_name() -> None:
    assert default_name("https://www.shop.example/a/b", TODAY) == "shop.example-20261211"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.es/a\u00f1o", "https://example.es/a%C3%B1o"),
        ("https://example.es/p?q=ni\u00f1o&x=1", "https://example.es/p?q=ni%C3%B1o&x=1"),
        ("https://b\u00fccher.example/", "https://xn--bcher-kva.example/"),
        ("https://example.com/already%20encoded?a=b", "https://example.com/already%20encoded?a=b"),
    ],
)
def test_ascii_url(url: str, expected: str) -> None:
    assert ascii_url(url) == expected


def test_fetch_rejects_non_http() -> None:
    with pytest.raises(CaptureError, match="not an http"):
        fetch("file:///etc/passwd")


# ----------------------------------------------------------------- cli


def test_cli_body_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    page = tmp_path / "saved.html"
    page.write_bytes(
        b"<html><title>Access Denied</title>Reference #18.6f0d2d17.1733900000.abc</html>"
    )
    corpus = tmp_path / "corpus"
    code = main(
        [
            "capture",
            "https://shop.example/p/1",
            "--vendor=akamai",
            "--category=challenge",
            "--name=denied",
            f"--corpus={corpus}",
            f"--body-file={page}",
            "--status=403",
        ]
    )
    assert code == 0
    meta = tomllib.loads((corpus / "akamai" / "challenge" / "denied.meta.toml").read_text("utf-8"))
    assert meta["source"]["status"] == 403
    assert "user_agent" not in meta["source"]
    assert "client" not in meta["source"]
    out = capsys.readouterr().out
    assert "set [expected] kind" in out
    assert "--client" in out


def test_cli_body_file_records_client(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    page = tmp_path / "saved.html"
    page.write_bytes(b"<html><title>ok</title></html>")
    code = main(
        [
            "capture",
            "https://shop.example/",
            "--vendor=akamai",
            "--category=healthy",
            "--name=home",
            f"--corpus={tmp_path}",
            f"--body-file={page}",
            "--client=scrapling impersonate chrome",
        ]
    )
    assert code == 0
    meta = tomllib.loads((tmp_path / "akamai" / "healthy" / "home.meta.toml").read_text("utf-8"))
    assert meta["source"]["client"] == "scrapling impersonate chrome"
    assert "--client" not in capsys.readouterr().out


def test_cli_reports_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["capture", "ftp://x", "--vendor=a", "--category=healthy", f"--corpus={tmp_path}"])
    assert code == 1
    assert "not an http" in capsys.readouterr().err
