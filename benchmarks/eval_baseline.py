"""Score per-site baselines on a sweep with two made-up URLs and inner pages per site.

    uv run python benchmarks/sweep_top_sites.py --sites-file sites.txt --probes 2 --inner 2 \\
        --out .eval/baseline.warc.gz
    uv run python benchmarks/eval_baseline.py .eval/baseline.warc.gz

For every site, a baseline is learned from the first made-up URL (missing) and a real
page, then tested on pages it hasn't seen:

- the second made-up URL: when it answers 2xx, it's a soft-404 and should be caught;
- every inner page it didn't learn from (from the sitemap or the homepage's links,
  answering 2xx): real pages, which must stay ok.

Two choices of real page are compared: the homepage, and the first inner page.
"""

from __future__ import annotations

import argparse
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from warcio.archiveiterator import ArchiveIterator

from gotblocked import Baseline, Fingerprint, Kind, inspect
from gotblocked.page import Page


def load(warc: Path) -> dict[str, dict[str, list[Page]]]:
    sites: dict[str, dict[str, list[Page]]] = defaultdict(lambda: defaultdict(list))
    with warc.open("rb") as fh:
        for record in ArchiveIterator(fh):
            if record.rec_type != "response" or record.http_headers is None:
                continue
            requested = record.rec_headers.get_header("X-Requested-URI") or ""
            role = record.rec_headers.get_header("X-Sweep-Role") or "?"
            page = Page(
                int(record.http_headers.get_statuscode() or 0),
                list(record.http_headers.headers),
                record.content_stream().read(5 * 1024 * 1024),
                record.rec_headers.get_header("WARC-Target-URI"),
                requested,
            )
            # A sitemap may list www.example.com pages for a sweep of example.com.
            site = (urlsplit(requested).hostname or "?").removeprefix("www.")
            sites[site][role].append(page)
    return sites


def ok2xx(page: Page) -> bool:
    return 200 <= page.status < 300


def verdict(page: Page, base: Baseline | None) -> Any:
    return inspect(
        page.status,
        page.headers,
        page.full_text,
        url=page.url,
        requested_url=page.requested_url,
        baseline=base,
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("warc", type=Path)
    parser.add_argument("--details", action="store_true", help="list every miss and false alarm")
    args = parser.parse_args()
    sites = load(args.warc)

    for real_role in ("home", "inner"):
        soft = caught = caught_before = 0
        inner_tested = false_alarms = 0
        silent = 0
        notes: list[str] = []
        for site, pages in sorted(sites.items()):
            probes, inner, home = (
                pages.get("probe", []),
                pages.get("inner", []),
                pages.get("home", []),
            )
            reals = home[:1] if real_role == "home" else inner[:1]
            if not probes or not reals:
                continue
            base = Baseline(
                missing=(Fingerprint.of_page(probes[0]),),
                real=tuple(Fingerprint.of_page(p) for p in reals if ok2xx(p)),
            )
            if not base.informative:
                silent += 1
            if len(probes) >= 2 and ok2xx(probes[1]):  # a made-up URL that answered 2xx
                test = probes[1]
                soft += 1
                with_base, without = verdict(test, base), verdict(test, None)
                caught += with_base.kind is Kind.SOFT_404
                caught_before += not without.ok
                if with_base.kind is not Kind.SOFT_404:
                    notes.append(f"  missed     {site:28s} {with_base.kind:12s} {test.url}")
            for page in inner:
                if page in reals or not ok2xx(page):
                    continue
                inner_tested += 1
                v = verdict(page, base)
                if any(e.startswith("baseline:") for e in v.evidence):
                    false_alarms += 1
                    notes.append(f"  FALSE      {site:28s} {v.evidence[0]:34s} {page.url}")
        print(f"\n== real page = {real_role}")
        print(f"soft-404s (2nd made-up URL answered 2xx): {soft}")
        print(f"  caught with baseline:    {caught} ({caught / soft:.0%})" if soft else "")
        print(f"  flagged without it:      {caught_before}")
        print(f"real inner pages tested: {inner_tested}, wrongly called soft-404: {false_alarms}")
        print(f"baselines that stayed silent (real page looks like the missing one): {silent}")
        if args.details:
            print("\n".join(notes))
    return 0


if __name__ == "__main__":
    sys.exit(main())
