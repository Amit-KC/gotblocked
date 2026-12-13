"""The examples run against a local server, so they can't silently rot."""

from __future__ import annotations

import asyncio
import importlib
import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "tests" / "corpus"
CHALLENGE = (CORPUS / "cloudflare/challenge/npmjs-home.html").read_bytes()
DENIED = (CORPUS / "akamai/challenge/akamai-home.html").read_bytes()
HEALTHY = b"<html><title>Shoes</title><body>" + b"<p>Real content.</p>" * 50 + b"</body></html>"


class _Handler(BaseHTTPRequestHandler):
    hits: dict[str, int] = {}  # noqa: RUF012 - shared request counter

    def do_GET(self) -> None:
        n = _Handler.hits[self.path] = _Handler.hits.get(self.path, 0) + 1
        headers: list[tuple[str, str]] = [("Content-Type", "text/html")]
        if self.path.startswith("/ok"):
            status, body = 200, HEALTHY
        elif self.path == "/challenge":
            status, body = 403, CHALLENGE
            headers.append(("cf-mitigated", "challenge"))
        elif self.path == "/challenge-200":  # a challenge served as a success
            status, body = 200, CHALLENGE
            headers.append(("cf-mitigated", "challenge"))
        elif self.path == "/denied":
            status, body = 403, DENIED
            headers.append(("akamai-grn", "x"))
        elif self.path == "/flaky":  # rate-limited once, then fine
            status, body = (429, b"") if n == 1 else (200, HEALTHY)
            headers.append(("Retry-After", "0"))
        else:
            status, body = 404, b"<title>Not Found</title>"
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def server() -> Iterator[str]:
    _Handler.hits = {}
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def _example(name: str) -> ModuleType:
    if str(ROOT / "examples") not in sys.path:
        sys.path.insert(0, str(ROOT / "examples"))
    return importlib.import_module(name)


# ----------------------------------------------------------------- polite crawler


def test_throttle_grows_on_blocks_and_recovers() -> None:
    crawler = _example("polite_crawler")
    t = crawler.Throttle(base=1.0, delay=1.0)
    assert t.blocked(None) == 3.0
    assert t.blocked(None) == 4.0  # capped at 4x the base
    assert t.blocked(30.0) == 30.0  # Retry-After wins
    t.succeeded()
    assert t.delay == 2.5
    for _ in range(10):
        t.succeeded()
    assert t.delay == pytest.approx(1.0, abs=0.01)


def test_polite_crawler(server: str, capsys: pytest.CaptureFixture[str]) -> None:
    crawler = _example("polite_crawler")
    urls = [f"{server}/ok", f"{server}/challenge", f"{server}/denied", f"{server}/flaky"]
    with httpx.Client() as client:
        result = crawler.crawl(urls, client, sleep=False)
    assert sorted(result.pages) == [f"{server}/flaky", f"{server}/ok"]
    assert {u: v.kind.value for u, v in result.skipped.items()} == {
        f"{server}/challenge": "challenge",
        f"{server}/denied": "blocked",
    }
    assert _Handler.hits["/challenge"] == crawler.MAX_ATTEMPTS  # retried, then given up
    assert _Handler.hits["/denied"] == 1  # refused: not retried
    assert "waiting" in capsys.readouterr().out


# ----------------------------------------------------------------- RAG


def test_rag_filter(server: str) -> None:
    rag = _example("rag_filter")

    async def run() -> tuple[list[Any], list[Any]]:
        async with httpx.AsyncClient() as client:
            return await rag.fetch_pages([f"{server}/ok", f"{server}/challenge"], client)

    pages, dropped = asyncio.run(run())
    assert [p.url for p in pages] == [f"{server}/ok"]
    assert [str(d) for d in dropped] == [f"{server}/challenge: challenge (cloudflare), retry later"]


def test_langchain_loader(server: str) -> None:
    pytest.importorskip("langchain_core")
    loader_mod = _example("langchain_loader")
    loader = loader_mod.GotBlockedWebLoader([f"{server}/ok", f"{server}/denied"])
    docs = loader.load()
    assert [d.metadata["source"] for d in docs] == [f"{server}/ok"]
    assert [d.verdict.kind.value for d in loader.dropped] == ["blocked"]

    async def run() -> list[Any]:
        return [d async for d in loader.alazy_load()]

    assert len(asyncio.run(run())) == 1


# ----------------------------------------------------------------- scrapy


def test_scrapy_spider(server: str, tmp_path: Path) -> None:
    out = tmp_path / "items.json"
    urls = f"{server}/ok-1,{server}/ok-2,{server}/denied,{server}/challenge,{server}/challenge-200"
    proc = subprocess.run(
        [
            sys.executable, "-m", "scrapy", "runspider", str(ROOT / "examples/scrapy_spider.py"),
            "-a", f"urls={urls}", "-O", str(out),
            "-s", "DOWNLOAD_DELAY=0", "-s", "AUTOTHROTTLE_ENABLED=False", "-s", "RETRY_TIMES=1",
            "-s", "TELNETCONSOLE_ENABLED=False",
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr[-2000:]
    items = json.loads(out.read_text())
    assert sorted(i["url"] for i in items) == [f"{server}/ok-1", f"{server}/ok-2"]
    assert "'gotblocked/kind/blocked': 1" in proc.stderr
    assert _Handler.hits["/challenge"] == 2  # first try + RETRY_TIMES=1
    assert _Handler.hits["/challenge-200"] == 2
    # the 403 is filtered by Scrapy before parse(); the 200 reaches it and is caught there
    assert proc.stderr.count("not the page") == 1
    assert "/challenge-200 is challenge" in proc.stderr
