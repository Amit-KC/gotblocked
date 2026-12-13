"""Keep block pages out of a RAG pipeline, with no framework.

    uv run python examples/rag_filter.py https://example.com/a https://example.com/b

A "Just a moment..." page or a captcha embedded into a vector store poisons every
answer that retrieves it. Fetch concurrently, keep only real pages, and report what
was dropped and why, so you can fetch it again later instead of silently losing it.
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass

import httpx

from gotblocked import Verdict, inspect_response


@dataclass(frozen=True)
class Page:
    url: str
    html: str


@dataclass(frozen=True)
class Dropped:
    url: str
    verdict: Verdict

    def __str__(self) -> str:
        retry = "retry later" if self.verdict.retryable else "don't retry"
        vendor = f" ({self.verdict.vendor})" if self.verdict.vendor else ""
        return f"{self.url}: {self.verdict.kind}{vendor}, {retry}"


async def fetch_pages(
    urls: list[str], client: httpx.AsyncClient, *, concurrency: int = 4
) -> tuple[list[Page], list[Dropped]]:
    """Fetch `urls`; return the real pages and the ones that weren't."""
    limit = asyncio.Semaphore(concurrency)

    async def one(url: str) -> Page | Dropped:
        async with limit:
            resp = await client.get(url)
        verdict = inspect_response(resp)  # httpx reads the body before returning
        return Page(str(resp.url), resp.text) if verdict.ok else Dropped(url, verdict)

    results = await asyncio.gather(*(one(u) for u in urls))
    pages = [r for r in results if isinstance(r, Page)]
    dropped = [r for r in results if isinstance(r, Dropped)]
    return pages, dropped


async def main(urls: list[str]) -> int:
    if not urls:
        print(__doc__)
        return 2
    async with httpx.AsyncClient(follow_redirects=True, timeout=30) as client:
        pages, dropped = await fetch_pages(urls, client)
    print(f"{len(pages)} pages ready to embed")
    for item in dropped:
        print(f"dropped {item}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
