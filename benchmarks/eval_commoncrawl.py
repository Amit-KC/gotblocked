"""Run gotblocked over a Common Crawl WARC file and pick pages to label by hand.

    uv run python benchmarks/eval_commoncrawl.py .eval/sample.warc.gz --out .eval/run

Common Crawl is a random-ish sample of the ordinary web, so it measures what the
test corpus can't: how often gotblocked flags pages in the wild, and how often
those flags are right.

Writes to --out (keep it out of git; .eval/ is ignored):
  verdicts.jsonl   one line per HTML response: url, status, verdict, title
  pages/           bodies of every flagged page and a random sample of ok pages
  summary.json     counts by kind, evidence and vendor

Then label the saved pages with benchmarks/label.py.
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import json
import random
import sys
import time
from pathlib import Path
from typing import Any

from warcio.archiveiterator import ArchiveIterator

from gotblocked import inspect
from gotblocked.page import Page

MAX_BODY = 5 * 1024 * 1024


def _is_html(content_type: str, body: bytes) -> bool:
    if "html" in content_type.lower():
        return True
    return not content_type and body.lstrip()[:1] == b"<"


def run(warc: Path, out: Path, sample_ok: int, seed: int, small_ok: int = 0) -> dict[str, Any]:
    pages_dir = out / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    counts: dict[str, collections.Counter[str]] = {
        k: collections.Counter() for k in ("kind", "evidence", "vendor", "status")
    }
    ok_reservoir: list[tuple[str, bytes]] = []
    small: dict[str, bytes] = {}
    saved: dict[str, str] = {}  # page id -> why it was saved: flag, ok-sample or small-ok
    seen_ok = 0
    total = html = 0
    started = time.perf_counter()

    with warc.open("rb") as fh, (out / "verdicts.jsonl").open("w", encoding="utf-8") as verdicts:
        for record in ArchiveIterator(fh):
            if record.rec_type != "response" or record.http_headers is None:
                continue
            total += 1
            url = record.rec_headers.get_header("WARC-Target-URI") or ""
            # Set by sweep_top_sites.py when the client followed redirects.
            requested = record.rec_headers.get_header("X-Requested-URI")
            status = int(record.http_headers.get_statuscode() or 0)
            headers = list(record.http_headers.headers)
            body = record.content_stream().read(MAX_BODY)
            content_type = record.http_headers.get_header("content-type") or ""
            if not _is_html(content_type, body):
                continue
            html += 1

            v = inspect(status, headers, body, url=url, requested_url=requested)
            rid = hashlib.sha1((requested or url).encode()).hexdigest()[:12]
            row = {
                "id": rid,
                "url": url,
                "requested_url": requested,
                "status": status,
                "bytes": len(body),
                "kind": v.kind.value,
                "vendor": v.vendor,
                "confidence": v.confidence.value,
                "evidence": list(v.evidence),
                "title": Page(status, headers, body, url).title[:160],
            }
            verdicts.write(json.dumps(row, ensure_ascii=False) + "\n")
            counts["kind"][v.kind.value] += 1
            counts["status"][str(status)] += 1
            counts["evidence"].update(v.evidence)
            if v.vendor:
                counts["vendor"][v.vendor] += 1

            if not v.ok:
                (pages_dir / f"{rid}.html").write_bytes(body)
                saved[rid] = "flag"
            else:  # reservoir sampling: a uniform sample of ok pages in one pass
                if len(body) <= small_ok:
                    small[rid] = body
                seen_ok += 1
                if len(ok_reservoir) < sample_ok:
                    ok_reservoir.append((rid, body))
                elif (j := rng.randrange(seen_ok)) < sample_ok:
                    ok_reservoir[j] = (rid, body)

    # Small ok pages are where missed challenges hide. They're saved as their own
    # group: not a random sample, so they find misses without skewing the miss rate.
    for rid, body in small.items():
        (pages_dir / f"{rid}.html").write_bytes(body)
        saved[rid] = "small-ok"
    for rid, body in ok_reservoir:
        (pages_dir / f"{rid}.html").write_bytes(body)
        saved[rid] = "ok-sample"
    (out / "saved.json").write_text(json.dumps(saved), encoding="utf-8")

    flagged = html - counts["kind"]["ok"]
    summary: dict[str, Any] = {
        "warc": warc.name,
        "responses": total,
        "html_responses": html,
        "flagged": flagged,
        "flagged_rate": round(flagged / html, 5) if html else 0,
        "ok_sampled": len(ok_reservoir),
        "small_ok_saved": sum(1 for v in saved.values() if v == "small-ok"),
        "seconds": round(time.perf_counter() - started, 1),
        **{name: dict(c.most_common()) for name, c in counts.items()},
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("warc", type=Path)
    parser.add_argument("--out", type=Path, default=Path(".eval/run"))
    parser.add_argument("--sample-ok", type=int, default=300, help="ok pages to save for labeling")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument(
        "--save-small-ok",
        type=int,
        default=0,
        metavar="BYTES",
        help="also save every ok page up to this size, as a separate group (default: off)",
    )
    args = parser.parse_args()
    summary = run(args.warc, args.out, args.sample_ok, args.seed, args.save_small_ok)
    print(json.dumps({k: v for k, v in summary.items() if k != "status"}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
