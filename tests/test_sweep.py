"""The top-sites sweep, end to end against a local server: fetch, WARC, verdicts."""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
CHALLENGE = (ROOT / "tests/corpus/cloudflare/challenge/npmjs-home.html").read_bytes()
HEALTHY = b"<html><title>Shop</title><body>" + b"<p>Real content.</p>" * 50 + b"</body></html>"


class _Sites(BaseHTTPRequestHandler):
    """Four fake sites under one server, told apart by their first path segment."""

    def do_GET(self) -> None:
        site, _, rest = self.path.lstrip("/").partition("/")
        rest = "/" + rest
        headers: list[tuple[str, str]] = [("Content-Type", "text/html")]
        status, body = 404, b"<title>Not Found</title>"
        host = self.headers["Host"]
        if rest == "/robots.txt":
            status, body = {
                "healthy": (
                    200,
                    f"User-agent: *\nAllow: /\nSitemap: http://{host}/healthy/sitemap.xml\n".encode(),
                ),
                "challenged": (200, b"User-agent: *\nDisallow: /challenged/gotblocked-probe\n"),
                "down": (500, b""),
                "gated": (404, b""),
            }[site]
            headers = [("Content-Type", "text/plain")]
        elif site == "healthy" and rest == "/sitemap.xml":
            locs = "".join(
                f"<url><loc>http://{host}/healthy/{p}</loc></url>"
                for p in ("", "about", "shop/hat")
            )
            status, body = 200, f"<urlset>{locs}</urlset>".encode()
            headers = [("Content-Type", "application/xml")]
        elif site == "healthy" and rest in ("/about", "/shop/hat"):
            status, body = 200, HEALTHY
        elif site in ("healthy", "challenged") and rest == "/":
            status, body = (200, HEALTHY) if site == "healthy" else (403, CHALLENGE)
            if site == "challenged":
                headers.append(("cf-mitigated", "challenge"))
        elif site == "gated" and rest == "/":
            status, body = 302, b""
            headers.append(("Location", "/gated/login"))
        elif site == "gated" and rest == "/login":
            status, body = 200, HEALTHY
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
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Sites)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def _run(*args: str) -> str:
    proc = subprocess.run(
        [sys.executable, *args], capture_output=True, text=True, timeout=120, check=False
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    return proc.stdout


def test_sweep_end_to_end(server: str, tmp_path: Path) -> None:
    sites = tmp_path / "sites.txt"
    sites.write_text("\n".join(f"{server}/{s}" for s in ("healthy", "challenged", "down", "gated")))
    warc = tmp_path / "sweep.warc.gz"
    _run(
        str(ROOT / "benchmarks/sweep_top_sites.py"),
        "--sites-file",
        str(sites),
        "--out",
        str(warc),
        "--delay",
        "0",
    )

    log = [json.loads(line) for line in warc.with_suffix(".log.jsonl").read_text().splitlines()]
    assert {"site": f"{server}/down", "skipped": "robots.txt unreachable"} in log
    assert any(e.get("skipped") == "robots.txt" and "challenged" in e["url"] for e in log)

    out = tmp_path / "run"
    _run(
        str(ROOT / "benchmarks/eval_commoncrawl.py"),
        str(warc),
        "--out",
        str(out),
        "--save-small-ok",
        "50000",
    )
    rows = {
        r["requested_url"]: r
        for r in map(json.loads, (out / "verdicts.jsonl").read_text().splitlines())
    }
    assert rows[f"{server}/healthy/"]["kind"] == "ok"
    assert rows[f"{server}/challenged/"]["kind"] == "challenge"
    assert rows[f"{server}/challenged/"]["vendor"] == "cloudflare"
    assert rows[f"{server}/gated/"]["kind"] == "login_wall"  # judged with the requested URL
    assert rows[f"{server}/gated/"]["url"] == f"{server}/gated/login"
    probe = next(r for u, r in rows.items() if u.startswith(f"{server}/healthy/gotblocked-probe-"))
    assert probe["kind"] == "gone"

    groups = json.loads((out / "saved.json").read_text())
    assert groups[rows[f"{server}/challenged/"]["id"]] == "flag"
    assert groups[rows[f"{server}/healthy/"]["id"]] in ("ok-sample", "small-ok")


def test_sweep_takes_inner_pages_from_the_sitemap(server: str, tmp_path: Path) -> None:
    archive_iterator: Any = importlib.import_module("warcio.archiveiterator").ArchiveIterator

    sites = tmp_path / "sites.txt"
    sites.write_text(f"{server}/healthy\n")
    warc = tmp_path / "sweep.warc.gz"
    _run(
        str(ROOT / "benchmarks/sweep_top_sites.py"),
        "--sites-file", str(sites), "--out", str(warc), "--delay", "0",
        "--probes", "2", "--inner", "2",
    )  # fmt: skip
    roles: dict[str, list[str]] = {}
    with warc.open("rb") as fh:
        for record in archive_iterator(fh):
            if record.rec_type == "response":
                role = record.rec_headers.get_header("X-Sweep-Role")
                roles.setdefault(role, []).append(record.rec_headers.get_header("X-Requested-URI"))
    assert sorted(roles["inner"]) == [f"{server}/healthy/about", f"{server}/healthy/shop/hat"]
    assert len(roles["probe"]) == 2
    assert roles["home"] == [f"{server}/healthy/"]
