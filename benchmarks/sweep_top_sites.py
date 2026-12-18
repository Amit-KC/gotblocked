"""Fetch the homepage and one made-up page of the top sites, politely, into a WARC file.

    uv run python benchmarks/sweep_top_sites.py --top 2000 --out .eval/sweep.warc.gz

Common Crawl is rarely blocked, so it can't tell how many vendor challenges
gotblocked misses. A plain client fetching popular sites gets challenged a lot.
This sweep records what it gets, and the result is scored with the same tools:

    uv run python benchmarks/eval_commoncrawl.py .eval/sweep.warc.gz --out .eval/sweep \
        --save-small-ok 20000
    uv run python benchmarks/label.py .eval/sweep

Politeness: robots.txt is honoured (RFC 9309), each site gets at most three requests
(robots.txt, the homepage, one made-up path), a second apart, and the client says
what it is in its user agent. Sites come from the Tranco list (tranco-list.eu), whose
list ID is recorded so the sweep can be repeated.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import http
import io
import json
import sys
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.request import urlopen
from urllib.robotparser import RobotFileParser

from warcio.statusandheaders import StatusAndHeaders
from warcio.warcwriter import WARCWriter

from gotblocked import __version__
from gotblocked.capture import CaptureError, Response, fetch

USER_AGENT = f"gotblocked-sweep/{__version__} (+https://github.com/Amit-KC/gotblocked)"
ROBOTS_AGENT = "gotblocked-sweep"
TRANCO_LATEST = "https://tranco-list.eu/api/lists/date/latest"
PER_SITE_DELAY = 1.0
# Headers that describe the bytes on the wire, which no longer match the decoded body.
DROP_HEADERS = frozenset({"content-encoding", "transfer-encoding", "content-length"})


def tranco_top(n: int) -> tuple[str, list[str]]:
    """(list ID, top n domains) from the latest Tranco list."""
    with urlopen(TRANCO_LATEST, timeout=30) as resp:
        meta = json.load(resp)
    with urlopen(f"https://tranco-list.eu/download/{meta['list_id']}/{n}", timeout=60) as resp:
        rows = csv.reader(io.TextIOWrapper(resp, encoding="utf-8"))
        return meta["list_id"], [domain for _, domain in rows][:n]


def site_base(entry: str) -> str:
    """A Tranco domain becomes https://domain; full URLs (for tests) are kept."""
    return entry.rstrip("/") if "://" in entry else f"https://{entry}"


class Sweep:
    def __init__(self, out: Path, timeout: float, delay: float = PER_SITE_DELAY) -> None:
        self.timeout = timeout
        self.delay = delay
        self._file = out.open("wb")
        self._writer = WARCWriter(self._file, gzip=True)
        self._lock = threading.Lock()
        self.log: list[dict[str, Any]] = []

    def close(self) -> None:
        self._file.close()

    def _get(self, url: str) -> Response | str:
        try:
            return fetch(url, user_agent=USER_AGENT, timeout=self.timeout)
        except CaptureError as err:
            return str(err)

    def _robots(self, base: str) -> RobotFileParser | None:
        """The site's rules, or None when the site must be skipped (RFC 9309)."""
        robots = RobotFileParser()
        resp = self._get(f"{base}/robots.txt")
        if isinstance(resp, str) or resp.status >= 500:
            return None  # unreachable: assume everything is disallowed
        if resp.status >= 400:
            robots.parse([])  # unavailable: everything is allowed
        else:
            robots.parse(resp.body.decode("utf-8", "replace").splitlines())
        return robots

    def _record(self, resp: Response) -> None:
        reason = ""
        with contextlib.suppress(ValueError):  # a non-standard status such as 444
            reason = http.HTTPStatus(resp.status).phrase
        headers = [(k, v) for k, v in resp.headers if k.lower() not in DROP_HEADERS]
        headers.append(("Content-Length", str(len(resp.body))))
        http_headers = StatusAndHeaders(
            f"{resp.status} {reason}".strip(), headers, protocol="HTTP/1.1"
        )
        record = self._writer.create_warc_record(
            resp.final_url,
            "response",
            payload=io.BytesIO(resp.body),
            http_headers=http_headers,
            warc_headers_dict={"X-Requested-URI": resp.url},
        )
        with self._lock:
            self._writer.write_record(record)

    def site(self, entry: str) -> None:
        base = site_base(entry)
        robots = self._robots(base)
        if robots is None:
            self.log.append({"site": entry, "skipped": "robots.txt unreachable"})
            return
        probe = f"{base}/gotblocked-probe-{uuid.uuid4().hex[:10]}"
        for url in (f"{base}/", probe):
            if not robots.can_fetch(ROBOTS_AGENT, url):
                self.log.append({"site": entry, "url": url, "skipped": "robots.txt"})
                continue
            time.sleep(self.delay)
            resp = self._get(url)
            if isinstance(resp, str):
                self.log.append({"site": entry, "url": url, "error": resp})
            else:
                self._record(resp)
                self.log.append({"site": entry, "url": url, "status": resp.status})


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--top", type=int, default=2000, help="how many Tranco sites (default 2000)"
    )
    parser.add_argument(
        "--sites-file", type=Path, help="one domain or base URL per line, instead of Tranco"
    )
    parser.add_argument("--out", type=Path, default=Path(".eval/sweep.warc.gz"))
    parser.add_argument("--workers", type=int, default=16, help="sites fetched in parallel")
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument(
        "--delay", type=float, default=PER_SITE_DELAY, help="seconds between requests to a site"
    )
    args = parser.parse_args()

    if args.sites_file:
        list_id = f"file:{args.sites_file.name}"
        sites = [s.strip() for s in args.sites_file.read_text().splitlines() if s.strip()]
    else:
        list_id, sites = tranco_top(args.top)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    print(f"sweeping {len(sites)} sites from {list_id} as {USER_AGENT!r}", flush=True)

    started = time.perf_counter()
    sweep = Sweep(args.out, args.timeout, args.delay)
    try:
        with ThreadPoolExecutor(args.workers) as pool:
            for n, _ in enumerate(pool.map(sweep.site, sites), 1):
                if n % 100 == 0:
                    print(f"  {n}/{len(sites)} sites", flush=True)
    finally:
        sweep.close()

    outcomes = Counter(
        "skipped" if "skipped" in e else "error" if "error" in e else "fetched" for e in sweep.log
    )
    info = {
        "list_id": list_id,
        "sites": len(sites),
        "user_agent": USER_AGENT,
        "date": time.strftime("%Y-%m-%d"),
        "seconds": round(time.perf_counter() - started),
        "outcomes": dict(outcomes),
    }
    args.out.with_suffix(".log.jsonl").write_text(
        "\n".join(json.dumps(e) for e in sweep.log) + "\n", encoding="utf-8"
    )
    args.out.with_suffix(".info.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    print(json.dumps(info, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
