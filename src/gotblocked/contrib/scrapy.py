"""Scrapy downloader middleware: a verdict for every response.

    # settings.py
    DOWNLOADER_MIDDLEWARES = {"gotblocked.contrib.scrapy.GotBlockedMiddleware": 585}

    # in a callback
    verdict = response.meta["gotblocked"]
    if not verdict.ok:
        ...

Every response's verdict is stored in `request.meta["gotblocked"]` (which callbacks
see as `response.meta["gotblocked"]`), and counted in the stats as
`gotblocked/kind/<kind>` and `gotblocked/vendor/<vendor>`.

Settings:

    GOTBLOCKED_ENABLED = True
    GOTBLOCKED_RETRY = False   # retry retryable verdicts (challenge, rate_limited, ...)
                               # with Scrapy's retry logic: RETRY_TIMES, dont_retry,
                               # max_retry_times all apply
    GOTBLOCKED_DROP = []       # kinds to drop with IgnoreRequest, e.g. ["blocked", "gone"]

Per request: `meta={"gotblocked_expect": "json"}` for API endpoints.

Scrapy's HttpErrorMiddleware drops non-2xx responses before your callback, so in
`parse()` the check that matters is for success statuses that aren't the page: 200
challenges, JavaScript shells, soft-404s.

Statuses in RETRY_HTTP_CODES (429, 503, ...) are left to Scrapy's RetryMiddleware, so
they're never retried twice. Retrying doesn't wait: pair it with AutoThrottle or a
DOWNLOAD_DELAY, because a block is a request to slow down.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Self

from scrapy.downloadermiddlewares.retry import get_retry_request
from scrapy.exceptions import IgnoreRequest, NotConfigured

from gotblocked.adapters import inspect_response
from gotblocked.verdict import Kind

if TYPE_CHECKING:
    from scrapy import Request, Spider
    from scrapy.crawler import Crawler
    from scrapy.http import Response

logger = logging.getLogger(__name__)

META_KEY = "gotblocked"
EXPECT_META_KEY = "gotblocked_expect"


class GotBlockedMiddleware:
    def __init__(self, crawler: Crawler) -> None:
        settings = crawler.settings
        if not settings.getbool("GOTBLOCKED_ENABLED", True):
            raise NotConfigured
        self.crawler = crawler
        self.retry = settings.getbool("GOTBLOCKED_RETRY", False)
        try:
            self.drop = frozenset(Kind(k) for k in settings.getlist("GOTBLOCKED_DROP"))
        except ValueError as err:
            raise ValueError(f"GOTBLOCKED_DROP: {err}") from err
        # Scrapy's RetryMiddleware already retries these statuses.
        self.left_to_scrapy = (
            frozenset(int(c) for c in settings.getlist("RETRY_HTTP_CODES"))
            if settings.getbool("RETRY_ENABLED")
            else frozenset[int]()
        )

    @classmethod
    def from_crawler(cls, crawler: Crawler) -> Self:
        return cls(crawler)

    def process_response(
        self, request: Request, response: Response, spider: Spider | None = None
    ) -> Request | Response:
        verdict = inspect_response(response, expect=request.meta.get(EXPECT_META_KEY))
        request.meta[META_KEY] = verdict
        stats = self.crawler.stats
        stats.inc_value(f"gotblocked/kind/{verdict.kind.value}")
        if verdict.vendor:
            stats.inc_value(f"gotblocked/vendor/{verdict.vendor}")
        if verdict.ok:
            return response

        logger.debug(
            "gotblocked: %s is %s (%s)",
            response.url,
            verdict.kind.value,
            ", ".join(verdict.evidence),
        )
        if (
            self.retry
            and verdict.retryable
            and response.status not in self.left_to_scrapy
            and not request.meta.get("dont_retry", False)
        ):
            spider = spider or self.crawler.spider
            assert spider is not None
            retry = get_retry_request(
                request, spider=spider, reason=f"gotblocked_{verdict.kind.value}"
            )
            if retry is not None:
                return retry
        if verdict.kind in self.drop:
            raise IgnoreRequest(f"gotblocked: {verdict.kind.value} at {response.url}")
        return response
