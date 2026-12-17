"""inspect_response() with real response objects from httpx, requests, aiohttp and Scrapy,
fetched from a local server that replays corpus pages."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import aiohttp
import httpx
import pytest
import requests
from scrapy.http import HtmlResponse, TextResponse

from gotblocked import Kind, inspect_response, inspect_response_async

CORPUS = Path(__file__).parent / "corpus"
DATADOME = (CORPUS / "datadome/challenge/etsy-home.html").read_bytes()
HEALTHY = b"<html><title>Shoes</title><body>" + b"<p>Real content.</p>" * 50 + b"</body></html>"

ROUTES: dict[str, tuple[int, list[tuple[str, str]], bytes]] = {
    "/etsy": (403, [("Content-Type", "text/html"), ("X-DataDome", "protected")], DATADOME),
    "/ok": (200, [("Content-Type", "text/html")], HEALTHY),
    "/slow": (429, [("Retry-After", "7"), ("Vary", "a"), ("Vary", "b")], b""),
    "/login": (200, [("Content-Type", "text/html")], HEALTHY),
    "/redirect": (302, [("Location", "/login")], b""),
}


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        status, headers, body = ROUTES[self.path]
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture(scope="module")
def server() -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


# ----------------------------------------------------------------- httpx


def test_httpx(server: str) -> None:
    v = inspect_response(httpx.get(f"{server}/etsy"))
    assert (v.kind, v.vendor) == (Kind.CHALLENGE, "datadome")
    assert inspect_response(httpx.get(f"{server}/ok")).ok


def test_httpx_follows_redirect_url(server: str) -> None:
    resp = httpx.get(f"{server}/redirect", follow_redirects=True)
    assert inspect_response(resp).kind is Kind.LOGIN_WALL  # final URL is /login


def test_httpx_unread_stream_is_a_clear_error(server: str) -> None:
    with (
        httpx.Client() as client,
        client.stream("GET", f"{server}/ok") as resp,
        pytest.raises(TypeError, match="can't read the response body"),
    ):
        inspect_response(resp)


def test_httpx_expect_json(server: str) -> None:
    v = inspect_response(httpx.get(f"{server}/ok"), expect="json")
    assert v.kind is Kind.BLOCKED
    assert v.evidence == ("expect:json-got-html",)


# ----------------------------------------------------------------- requests


def test_requests(server: str) -> None:
    v = inspect_response(requests.get(f"{server}/etsy", timeout=10))
    assert (v.kind, v.vendor) == (Kind.CHALLENGE, "datadome")
    v = inspect_response(requests.get(f"{server}/slow", timeout=10))
    assert (v.kind, v.retry_after) == (Kind.RATE_LIMITED, 7.0)


# ----------------------------------------------------------------- aiohttp


def test_aiohttp(server: str) -> None:
    async def run() -> None:
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{server}/etsy") as resp:
                with pytest.raises(TypeError, match="inspect_response_async"):
                    inspect_response(resp)  # body not read yet
                v = await inspect_response_async(resp)
                assert (v.kind, v.vendor) == (Kind.CHALLENGE, "datadome")
                assert inspect_response(resp).vendor == "datadome"  # now it's read
            async with session.get(f"{server}/slow") as resp:
                v = await inspect_response_async(resp)
                assert (v.kind, v.retry_after) == (Kind.RATE_LIMITED, 7.0)

    asyncio.run(run())


def test_async_accepts_sync_responses(server: str) -> None:
    resp = httpx.get(f"{server}/etsy")
    assert asyncio.run(inspect_response_async(resp)).vendor == "datadome"


# ----------------------------------------------------------------- scrapy


def test_scrapy_response() -> None:
    resp = HtmlResponse(
        url="https://www.etsy.com/",
        status=403,
        headers={"X-DataDome": "protected", "Set-Cookie": ["a=1", "b=2"]},
        body=DATADOME,
    )
    v = inspect_response(resp)
    assert (v.kind, v.vendor) == (Kind.CHALLENGE, "datadome")
    ok = TextResponse(url="https://shop.example/", status=200, body=HEALTHY)
    assert inspect_response(ok).ok


# ----------------------------------------------------------------- errors


def test_unknown_objects_are_rejected() -> None:
    with pytest.raises(TypeError, match="pass status, headers and body"):
        inspect_response(object())

    class NoStatus:
        content = b""

    with pytest.raises(TypeError, match="status"):
        inspect_response(NoStatus())


def test_scrapy_redirect_to_login() -> None:
    from scrapy import Request

    request = Request(
        "https://shop.example/login", meta={"redirect_urls": ["https://shop.example/orders"]}
    )
    resp = HtmlResponse(url=request.url, status=200, body=HEALTHY, request=request)
    assert inspect_response(resp).kind is Kind.LOGIN_WALL
    direct = Request("https://shop.example/login")
    assert inspect_response(
        HtmlResponse(url=direct.url, status=200, body=HEALTHY, request=direct)
    ).ok
