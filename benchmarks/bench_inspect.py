"""Time `inspect()` on every corpus page.

    uv run python benchmarks/bench_inspect.py

Target: well under 1 ms per page. Healthy pages (large) are the slow case.
"""

from __future__ import annotations

import statistics
import sys
import time
import tomllib
from pathlib import Path

from gotblocked import inspect

CORPUS = Path(__file__).resolve().parent.parent / "tests" / "corpus"
ROUNDS = 50


def main() -> int:
    cases: list[tuple[str, int, dict[str, str], bytes]] = []
    for meta_path in sorted(CORPUS.glob("*/*/*.meta.toml")):
        meta = tomllib.loads(meta_path.read_text("utf-8"))
        body = meta_path.with_name(meta_path.name.removesuffix(".meta.toml") + ".html").read_bytes()
        name = meta_path.relative_to(CORPUS).as_posix().removesuffix(".meta.toml")
        cases.append((name, meta["source"]["status"], dict(meta.get("headers", {})), body))

    per_page: list[tuple[float, str, int]] = []
    for name, status, headers, body in cases:
        inspect(status, headers, body)  # warm up
        start = time.perf_counter()
        for _ in range(ROUNDS):
            inspect(status, headers, body)
        per_page.append(((time.perf_counter() - start) / ROUNDS * 1000, name, len(body)))

    times = sorted(t for t, _, _ in per_page)
    print(f"{len(cases)} pages x {ROUNDS} rounds (bytes bodies)")
    print(
        f"mean {statistics.mean(times):.3f} ms   median {statistics.median(times):.3f} ms   ",
        end="",
    )
    print(f"p95 {times[int(len(times) * 0.95) - 1]:.3f} ms   max {times[-1]:.3f} ms")
    print("slowest:")
    for t, name, size in sorted(per_page, reverse=True)[:5]:
        print(f"  {t:.3f} ms  {size // 1024:>4} KB  {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
