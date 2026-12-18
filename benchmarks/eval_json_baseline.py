"""Score JSON baselines on public APIs that answer 200 for an ID that doesn't exist.

    uv run python benchmarks/eval_json_baseline.py

For each API, a baseline is learned from one real ID and one made-up ID, then tested
on other real IDs (which must stay ok) and other made-up IDs (which should be
soft_404). About 30 requests in all, half a second apart.
"""

from __future__ import annotations

import sys
import time
from urllib.request import Request, urlopen

from gotblocked import Baseline, Fingerprint, Kind, __version__, inspect

UA = f"gotblocked-eval/{__version__} (+https://github.com/Amit-KC/gotblocked)"

# name: (URL template, [real IDs: first one learns], [made-up IDs: first one learns])
APIS: dict[str, tuple[str, list[str], list[str]]] = {
    "Hacker News items": (
        "https://hacker-news.firebaseio.com/v0/item/{}.json",
        ["8863", "121003", "1"],
        ["999999999999", "888888888888", "777777777777"],
    ),
    "iTunes lookup": (
        "https://itunes.apple.com/lookup?id={}",
        ["909253", "471744", "1419227"],
        ["1", "2", "3"],
    ),
    "archive.org metadata": (
        "https://archive.org/metadata/{}",
        ["nasa", "texts", "opensource_movies"],
        ["gotblocked-probe-7f3k2", "gotblocked-probe-91aa0", "gotblocked-probe-c03d1"],
    ),
    "Open Food Facts": (
        "https://world.openfoodfacts.org/api/v0/product/{}.json",
        ["737628064502", "3017620422003", "5449000000996"],
        ["0000000000017", "0000000000024", "0000000000031"],
    ),
    "REST Countries (every reply the same)": (
        "https://restcountries.com/v3.1/alpha/{}",
        ["np", "fr", "jp"],
        ["zz", "qq", "xq"],
    ),
}


def get(url: str) -> tuple[int, list[tuple[str, str]], bytes]:
    request = Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urlopen(request, timeout=30) as resp:
            return resp.status, list(resp.headers.items()), resp.read(2_000_000)
    except Exception as err:  # an HTTP error still has a status
        status = getattr(err, "code", 0)
        headers = list(getattr(err, "headers", {}).items()) if hasattr(err, "headers") else []
        body = err.read() if hasattr(err, "read") else b""
        return status, headers, body


def fingerprint(
    template: str, fetched: dict[str, tuple[int, list[tuple[str, str]], bytes]], item: str
) -> Fingerprint:
    status, headers, body = fetched[item]
    url = template.format(item)
    return Fingerprint.of(status, headers, body, url=url, requested_url=url)


def main() -> int:
    totals = {"missing": 0, "caught": 0, "real": 0, "false": 0}
    for name, (template, reals, missings) in APIS.items():
        fetched: dict[str, tuple[int, list[tuple[str, str]], bytes]] = {}
        for item in reals + missings:
            fetched[item] = get(template.format(item))
            time.sleep(0.5)

        base = Baseline(
            missing=(fingerprint(template, fetched, missings[0]),),
            real=(fingerprint(template, fetched, reals[0]),),
        )
        line = [f"{name:40s} informative={base.informative!s:5s}"]
        for role, items in (("missing", missings[1:]), ("real", reals[1:])):
            for item in items:
                status, headers, body = fetched[item]
                url = template.format(item)
                v = inspect(status, headers, body, url=url, requested_url=url, baseline=base)
                totals[role] += 1
                if role == "missing":
                    totals["caught"] += v.kind is Kind.SOFT_404
                else:
                    totals["false"] += v.kind is Kind.SOFT_404
                line.append(f"{role} {item}: {status} {v.kind}")
        print("\n  ".join(line))
    print(
        f"\nmade-up IDs caught: {totals['caught']}/{totals['missing']}   "
        f"real IDs called soft-404: {totals['false']}/{totals['real']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
