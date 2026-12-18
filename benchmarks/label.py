"""Label the pages an evaluation saved, then report precision and miss rate.

    uv run python benchmarks/label.py .eval/run            # label (resumes where you stopped)
    uv run python benchmarks/label.py .eval/run --report   # numbers so far

For each page you see the verdict, the evidence and the page's readable text, and
answer whether the verdict is right. Flagged pages come first: they give precision
("when gotblocked says blocked, how often is it right?"). Then a random sample of
ok pages: they give the miss rate ("how many real blocks does it call ok?").

Pages are shown as text, never opened in a browser: they're third-party pages, and a
browser would run their scripts.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from gotblocked import Kind
from gotblocked.page import Page

KINDS = [k.value for k in Kind]


def _load(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _groups(run: Path) -> dict[str, str]:
    """Why each saved page was saved: flag, ok-sample or small-ok."""
    path = run / "saved.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    rows = _load(run / "verdicts.jsonl")  # older runs: infer from the verdict
    saved = {p.stem for p in (run / "pages").glob("*.html")}
    return {r["id"]: "flag" if r["kind"] != "ok" else "ok-sample" for r in rows if r["id"] in saved}


def _to_label(run: Path) -> list[dict[str, Any]]:
    saved = {p.stem for p in (run / "pages").glob("*.html")}
    rows = [r for r in _load(run / "verdicts.jsonl") if r["id"] in saved]
    done = {r["id"] for r in _load(run / "labels.jsonl")}
    flagged = [r for r in rows if r["kind"] != "ok" and r["id"] not in done]
    ok = [r for r in rows if r["kind"] == "ok" and r["id"] not in done]
    random.Random(0).shuffle(ok)
    return flagged + ok


def _show(run: Path, row: dict[str, Any], n: int, total: int, chars: int) -> None:
    body = (run / "pages" / f"{row['id']}.html").read_bytes()
    text = Page(row["status"], None, body, row["url"]).visible_text
    head = {"flag": "FLAGGED", "ok-sample": "ok sample", "small-ok": "small ok page"}[row["group"]]
    vendor = f" ({row['vendor']})" if row["vendor"] else ""
    print(f"\n[{n}/{total}] {head}: {row['kind']}{vendor}, {row['confidence']} confidence")
    print(f"  evidence: {', '.join(row['evidence'])}")
    print(f"  url:      {row['url']}")
    print(f"  status:   {row['status']}, {row['bytes'] // 1024} KB, title: {row['title']!r}")
    print(f"  text:     {text[:chars]}{' ...' if len(text) > chars else ''}")


def label(run: Path) -> None:
    queue = _to_label(run)
    groups = _groups(run)
    for row in queue:
        row["group"] = groups.get(row["id"], "ok-sample")
    if not queue:
        print("Nothing left to label.")
        return
    with (run / "labels.jsonl").open("a", encoding="utf-8") as out:
        for n, row in enumerate(queue, 1):
            chars = 600
            while True:
                _show(run, row, n, len(queue), chars)
                answer = input("  Right? [y]es [n]o [u]nsure [m]ore text [q]uit: ").strip().lower()
                if answer == "m":
                    chars *= 4
                    continue
                if answer in ("y", "n", "u", "q"):
                    break
            if answer == "q":
                return
            true_kind = row["kind"] if answer == "y" else None
            note = ""
            if answer == "n":
                while true_kind not in KINDS:
                    true_kind = input(f"  What is it really? ({', '.join(KINDS)}): ").strip()
                note = input("  Note (optional): ").strip()
            out.write(
                json.dumps(
                    {
                        "id": row["id"],
                        "verdict": row["kind"],
                        "evidence": row["evidence"],
                        "source": row["group"],
                        "answer": {"y": "right", "n": "wrong", "u": "unsure"}[answer],
                        "true_kind": true_kind,
                        "note": note,
                    }
                )
                + "\n"
            )
            out.flush()


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% confidence interval for a proportion: honest with small samples."""
    if n == 0:
        return (0.0, 1.0)
    p = successes / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (max(0.0, centre - half), min(1.0, centre + half))


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def report(run: Path, labels_path: Path | None = None) -> None:
    """Score a run's verdicts against labels of what each page really is.

    Labels can come from another run of the same WARC file (--labels): a label
    records the page's true kind, so it scores any version of gotblocked.
    """
    summary = json.loads((run / "summary.json").read_text(encoding="utf-8"))
    verdicts = {r["id"]: r for r in _load(run / "verdicts.jsonl")}
    labels = [r for r in _load(labels_path or run / "labels.jsonl") if r["id"] in verdicts]
    known = [r for r in labels if r["true_kind"] is not None]
    print(f"{summary['warc']}: {summary['html_responses']} HTML responses, "
          f"{summary['flagged']} flagged ({_pct(summary['flagged_rate'])})")  # fmt: skip

    flags = [r for r in known if verdicts[r["id"]]["kind"] != "ok"]
    exact = sum(r["true_kind"] == verdicts[r["id"]]["kind"] for r in flags)
    not_page = sum(r["true_kind"] != "ok" for r in flags)
    for name, hits in (("exact kind", exact), ("not the page", not_page)):
        lo, hi = wilson(hits, len(flags))
        rate = _pct(hits / len(flags)) if flags else "-"
        print(
            f"Precision ({name}): {hits}/{len(flags)} = {rate}  (95% CI {_pct(lo)} to {_pct(hi)})"
        )
    by_evidence: Counter[str] = Counter()
    right_by_evidence: Counter[str] = Counter()
    for r in flags:
        v = verdicts[r["id"]]
        key = v["evidence"][0] if v["evidence"] else "?"
        by_evidence[key] += 1
        right_by_evidence[key] += r["true_kind"] == v["kind"]
    for key, n in by_evidence.most_common():
        print(f"  {key:40s} {right_by_evidence[key]}/{n} right")

    sample = [r for r in known if r.get("source", "ok-sample") == "ok-sample"]
    sample = [r for r in sample if verdicts[r["id"]]["kind"] == "ok"]
    missed = [r for r in sample if r["true_kind"] != "ok"]
    lo, hi = wilson(len(missed), len(sample))
    rate = _pct(len(missed) / len(sample)) if sample else "-"
    print(f"\nMiss rate (random sample of ok pages): {len(missed)}/{len(sample)} = {rate}"
          f"  (95% CI {_pct(lo)} to {_pct(hi)})")  # fmt: skip
    for kind, n in Counter(r["true_kind"] for r in missed).most_common():
        print(f"  missed {kind}: {n}")

    small = [
        r for r in known if r.get("source") == "small-ok" and verdicts[r["id"]]["kind"] == "ok"
    ]
    if small:
        found = [r for r in small if r["true_kind"] != "ok"]
        print(f"Misses found among small ok pages (not a random sample): {len(found)}/{len(small)}")
        for kind, n in Counter(r["true_kind"] for r in found).most_common():
            print(f"  missed {kind}: {n}")

    dropped = [r for r in known if r.get("source") == "flag" and verdicts[r["id"]]["kind"] == "ok"]
    if dropped:
        fixed = sum(r["true_kind"] == "ok" for r in dropped)
        now_missed = len(dropped) - fixed
        print(f"\nFlags this version no longer raises: {len(dropped)}", end="")
        print(f" ({fixed} were false alarms, {now_missed} were real and are now missed)")
    unsure = len(labels) - len(known)
    if unsure:
        print(f"\n({unsure} labelled unsure, left out)")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("run", type=Path, help="the --out folder of an evaluation")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--labels", type=Path, help="labels from another run of the same WARC")
    args = parser.parse_args()
    # Pages are in every language; a Windows console would crash on most of them.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    report(args.run, args.labels) if args.report else label(args.run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
