"""A polite httpx crawler: slows down when it's challenged, gives up when it's refused.

    uv run python examples/polite_crawler.py https://example.com/a https://example.com/b

gotblocked only tells you what you got. What to do about it is this crawler's policy:

- ok: keep the page, and let the delay recover towards the base delay.
- retryable (challenge, rate_limited, ...): wait longer, then try again later.
  A block multiplies the delay by 3, capped at 4x the base; each success halves the
  extra. The cap matters: a crawler that keeps growing its delay on every block ends
  up stuck at its maximum and never recovers.
- not retryable (blocked, gone, js_required, ...): skip the URL. Retrying the same
  way won't help.
"""

from __future__ import annotations

import sys
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field

import httpx

from gotblocked import Verdict, inspect_response

BASE_DELAY = 1.0  # seconds between requests to the same site
MAX_DELAY = 4 * BASE_DELAY
BLOCK_FACTOR = 3.0
RECOVERY_FACTOR = 0.5
MAX_ATTEMPTS = 3


@dataclass
class Throttle:
    """One site's delay: grows on blocks, recovers on successes, never below the base."""

    base: float = BASE_DELAY
    delay: float = BASE_DELAY

    def blocked(self, retry_after: float | None) -> float:
        self.delay = min(self.delay * BLOCK_FACTOR, MAX_DELAY)
        # Retry-After is the site's own answer: honour it even above our cap.
        return max(self.delay, retry_after or 0.0)

    def succeeded(self) -> None:
        self.delay = self.base + (self.delay - self.base) * RECOVERY_FACTOR


@dataclass
class Result:
    pages: dict[str, str] = field(default_factory=dict[str, str])
    skipped: dict[str, Verdict] = field(default_factory=dict[str, Verdict])


def crawl(
    urls: Iterable[str],
    client: httpx.Client,
    *,
    sleep: bool = True,
    base_delay: float = BASE_DELAY,
) -> Result:
    result = Result()
    throttle = Throttle(base=base_delay, delay=base_delay)
    queue = deque((url, 1) for url in urls)
    while queue:
        url, attempt = queue.popleft()
        verdict = inspect_response(client.get(url))
        if verdict.ok:
            result.pages[url] = verdict.kind.value
            throttle.succeeded()
            wait = throttle.delay
        elif verdict.retryable and attempt < MAX_ATTEMPTS:
            wait = throttle.blocked(verdict.retry_after)
            print(f"{verdict.kind} at {url} ({', '.join(verdict.evidence)}): waiting {wait:.1f}s")
            queue.append((url, attempt + 1))
        else:
            print(f"skipping {url}: {verdict.kind} ({', '.join(verdict.evidence)})")
            result.skipped[url] = verdict
            wait = throttle.delay
        if sleep and queue:
            time.sleep(wait)
    return result


def main(urls: list[str]) -> int:
    if not urls:
        print(__doc__)
        return 2
    with httpx.Client(follow_redirects=True, timeout=30) as client:
        result = crawl(urls, client)
    print(f"\n{len(result.pages)} pages kept, {len(result.skipped)} skipped")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
