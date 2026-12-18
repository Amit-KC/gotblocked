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
import gzip
import html
import http
import io
import json
import random
import re
import sys
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit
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
    def __init__(
        self,
        out: Path,
        timeout: float,
        delay: float = PER_SITE_DELAY,
        probes: int = 1,
        inner: int = 0,
    ) -> None:
        self.probes = probes
        self.inner = inner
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
        except Exception as err:  # one odd URL must not end a long sweep
            return f"{type(err).__name__}: {err}"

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

    def _record(self, resp: Response, role: str) -> None:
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
            warc_headers_dict={"X-Requested-URI": resp.url, "X-Sweep-Role": role},
        )
        with self._lock:
            self._writer.write_record(record)

    def _fetch(self, entry: str, url: str, role: str, robots: RobotFileParser) -> Response | None:
        if not robots.can_fetch(ROBOTS_AGENT, url):
            self.log.append({"site": entry, "url": url, "skipped": "robots.txt"})
            return None
        time.sleep(self.delay)
        resp = self._get(url)
        if isinstance(resp, str):
            self.log.append({"site": entry, "url": url, "error": resp})
            return None
        self._record(resp, role)
        self.log.append({"site": entry, "url": url, "role": role, "status": resp.status})
        return resp

    def site(self, entry: str) -> None:
        try:
            self._site(entry)
        except Exception as err:  # one site's surprise must not end the sweep
            self.log.append({"site": entry, "error": f"{type(err).__name__}: {err}"})

    def _site(self, entry: str) -> None:
        base = site_base(entry)
        robots = self._robots(base)
        if robots is None:
            self.log.append({"site": entry, "skipped": "robots.txt unreachable"})
            return
        home = self._fetch(entry, f"{base}/", "home", robots)
        for _ in range(self.probes):
            self._fetch(entry, f"{base}/gotblocked-probe-{uuid.uuid4().hex[:10]}", "probe", robots)
        if home is None or not self.inner:
            return
        # Real inner pages: from the sitemap (pages the site says exist), else from
        # the homepage's links.
        urls = self._sitemap_pages(entry, base, home, robots) or inner_links(home, self.inner)
        for url in urls[: self.inner]:
            self._fetch(entry, url, "inner", robots)

    def _sitemap_pages(
        self, entry: str, base: str, home: Response, robots: RobotFileParser
    ) -> list[str]:
        sitemaps = list(robots.site_maps() or []) or [f"{base}/sitemap.xml"]
        locs = self._sitemap_locs(entry, sitemaps[0], robots)
        if locs and _SITEMAP_INDEX_MARK in locs:  # an index: open its first sitemap
            children = [u for u in locs if u != _SITEMAP_INDEX_MARK]
            locs = self._sitemap_locs(entry, children[0], robots) if children else []
        site = (urlsplit(home.final_url).hostname or "").removeprefix("www.")
        home_path = urlsplit(home.final_url).path.rstrip("/")
        pages = [
            u
            for u in locs
            if (urlsplit(u).hostname or "").removeprefix("www.") == site
            and urlsplit(u).path.rstrip("/") not in ("", home_path)
            and not _SKIP_PATH_RE.search(urlsplit(u).path)
        ][:2000]
        rng = random.Random(entry)  # the same pages on every run
        return rng.sample(pages, min(self.inner, len(pages)))

    def _sitemap_locs(self, entry: str, url: str, robots: RobotFileParser) -> list[str]:
        if not robots.can_fetch(ROBOTS_AGENT, url):
            return []
        time.sleep(self.delay)
        resp = self._get(url)
        if isinstance(resp, str) or resp.status != 200:
            self.log.append({"site": entry, "url": url, "sitemap": "unavailable"})
            return []
        body = resp.body
        if body[:2] == b"\x1f\x8b":  # a .xml.gz file
            try:
                body = gzip.decompress(body)
            except (OSError, EOFError):  # cut off at the size limit, or not really gzip
                return []
        text = body[:5_000_000].decode("utf-8", "replace")
        locs = [html.unescape(u.strip()) for u in _LOC_RE.findall(text)]
        self.log.append({"site": entry, "url": url, "sitemap": len(locs)})
        return [_SITEMAP_INDEX_MARK, *locs] if "<sitemapindex" in text else locs


_LOC_RE = re.compile(r"<loc>\s*([^<]+?)\s*</loc>", re.I)
_SITEMAP_INDEX_MARK = "<sitemapindex>"

_HREF_RE = re.compile(r"""<a\b[^>]*?\bhref=["']([^"'#]+)["']""", re.I)
_SKIP_PATH_RE = re.compile(
    r"log-?in|log-?out|sign-?(in|up|out)|register|account|cart|checkout|"
    r"\.(pdf|jpe?g|png|gif|svg|zip|mp4|xml|json)$",
    re.I,
)


def inner_links(home: Response, n: int) -> list[str]:
    """Up to n distinct same-site links from the homepage, likely to be real pages."""
    html = home.body[:500_000].decode("utf-8", "replace")
    site = urlsplit(home.final_url)
    found: list[str] = []
    for href in _HREF_RE.findall(html):
        url = urljoin(home.final_url, href.strip())
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or parts.hostname != site.hostname:
            continue
        if parts.path in ("", "/") or _SKIP_PATH_RE.search(parts.path):
            continue
        clean = f"{parts.scheme}://{parts.netloc}{parts.path}"
        if clean not in found:
            found.append(clean)
        if len(found) == n:
            break
    return found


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
    parser.add_argument("--skip", type=int, default=0, help="skip the first N Tranco sites")
    parser.add_argument(
        "--exclude-file", type=Path, help="sites to leave out, one per line (e.g. a tuning set)"
    )
    parser.add_argument("--out", type=Path, default=Path(".eval/sweep.warc.gz"))
    parser.add_argument("--workers", type=int, default=16, help="sites fetched in parallel")
    parser.add_argument("--timeout", type=float, default=20.0)
    parser.add_argument(
        "--delay", type=float, default=PER_SITE_DELAY, help="seconds between requests to a site"
    )
    parser.add_argument("--probes", type=int, default=1, help="made-up URLs per site (default 1)")
    parser.add_argument(
        "--inner", type=int, default=0, help="real inner pages per site, linked from its homepage"
    )
    args = parser.parse_args()

    if args.sites_file:
        list_id = f"file:{args.sites_file.name}"
        sites = [s.strip() for s in args.sites_file.read_text().splitlines() if s.strip()]
    else:
        list_id, sites = tranco_top(args.skip + args.top)
        sites = sites[args.skip :]
    if args.exclude_file:
        excluded = {s.strip() for s in args.exclude_file.read_text().splitlines() if s.strip()}
        sites = [s for s in sites if s not in excluded]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    print(f"sweeping {len(sites)} sites from {list_id} as {USER_AGENT!r}", flush=True)

    started = time.perf_counter()
    sweep = Sweep(args.out, args.timeout, args.delay, args.probes, args.inner)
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
