"""A Scrapy spider that only parses real pages.

    uv run scrapy runspider examples/scrapy_spider.py -a urls=https://example.com/a,https://example.com/b

The middleware attaches a verdict to every response. Challenges are retried with
Scrapy's own retry budget, refusals and missing pages are dropped, and AutoThrottle
slows the crawl down when the site pushes back. Stats at the end of the crawl count
every kind and vendor seen (gotblocked/kind/..., gotblocked/vendor/...).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import scrapy
from scrapy.http import Response

from gotblocked import Verdict


class ProductSpider(scrapy.Spider):
    name = "products"

    custom_settings = {  # noqa: RUF012 - Scrapy reads this class attribute
        "DOWNLOADER_MIDDLEWARES": {"gotblocked.contrib.scrapy.GotBlockedMiddleware": 585},
        "GOTBLOCKED_RETRY": True,  # retry challenges and rate limits (RETRY_TIMES applies)
        "GOTBLOCKED_DROP": ["blocked", "gone"],  # nothing to gain from these
        "AUTOTHROTTLE_ENABLED": True,  # Scrapy retries immediately: let it slow down
        "DOWNLOAD_DELAY": 1.0,
        "LOG_LEVEL": "INFO",
    }

    def __init__(self, urls: str = "", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.start_urls = [u for u in urls.split(",") if u]

    def parse(self, response: Response, **kwargs: Any) -> Iterator[dict[str, Any]]:
        verdict: Verdict = response.meta["gotblocked"]
        if not verdict.ok:
            # Scrapy filters non-2xx responses out before parse(), so what arrives here
            # is a *success* status that isn't the page: a 200 challenge whose retries
            # ran out, a JavaScript shell, a soft-404. Without the check, it's an item.
            self.logger.warning(
                "not the page: %s is %s (%s)", response.url, verdict.kind, verdict.evidence
            )
            return
        yield {"url": response.url, "title": response.css("title::text").get()}
