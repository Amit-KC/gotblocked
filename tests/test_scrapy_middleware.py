from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from scrapy import Request, Spider
from scrapy.crawler import Crawler
from scrapy.exceptions import IgnoreRequest, NotConfigured
from scrapy.http import HtmlResponse
from scrapy.utils.test import get_crawler

from gotblocked import Kind, Verdict
from gotblocked.contrib.scrapy import GotBlockedMiddleware

CORPUS = Path(__file__).parent / "corpus"
NPM_CHALLENGE = (CORPUS / "cloudflare/challenge/npmjs-home.html").read_bytes()
AKAMAI_DENIED = (CORPUS / "akamai/challenge/akamai-home.html").read_bytes()
HEALTHY = b"<html><title>Shoes</title>" + b"<p>Real content.</p>" * 50


def _setup(settings: dict[str, Any] | None = None) -> tuple[Crawler, GotBlockedMiddleware]:
    crawler = get_crawler(Spider, settings or {})
    crawler.spider = Spider.from_crawler(crawler, name="test")
    if crawler.stats is None:  # pyright: ignore[reportUnnecessaryComparison]
        pytest.skip("this Scrapy version doesn't create stats in get_crawler")
    return crawler, GotBlockedMiddleware.from_crawler(crawler)


def _response(
    status: int,
    body: bytes,
    headers: dict[str, str] | None = None,
    meta: dict[str, Any] | None = None,
) -> tuple[Request, HtmlResponse]:
    request = Request("https://shop.example/p/1", meta=meta or {})
    response = HtmlResponse(
        url=request.url, status=status, headers=headers or {}, body=body, request=request
    )
    return request, response


def test_verdict_is_attached_and_counted() -> None:
    crawler, mw = _setup()
    request, response = _response(403, NPM_CHALLENGE, {"cf-mitigated": "challenge"})
    assert mw.process_response(request, response) is response
    verdict = response.meta["gotblocked"]
    assert isinstance(verdict, Verdict)
    assert (verdict.kind, verdict.vendor) == (Kind.CHALLENGE, "cloudflare")
    assert crawler.stats is not None
    assert crawler.stats.get_value("gotblocked/kind/challenge") == 1
    assert crawler.stats.get_value("gotblocked/vendor/cloudflare") == 1


def test_healthy_pages_pass_through() -> None:
    crawler, mw = _setup()
    request, response = _response(200, HEALTHY)
    assert mw.process_response(request, response) is response
    assert response.meta["gotblocked"].ok
    assert crawler.stats is not None
    assert crawler.stats.get_value("gotblocked/kind/ok") == 1


def test_retry_is_opt_in() -> None:
    _, mw = _setup()
    request, response = _response(200, NPM_CHALLENGE, {"cf-mitigated": "challenge"})
    assert mw.process_response(request, response) is response

    crawler, mw = _setup({"GOTBLOCKED_RETRY": True, "RETRY_TIMES": 1})
    request, response = _response(200, NPM_CHALLENGE, {"cf-mitigated": "challenge"})
    retry = mw.process_response(request, response)
    assert isinstance(retry, Request)
    assert retry.meta["retry_times"] == 1
    assert crawler.stats is not None
    assert crawler.stats.get_value("retry/reason_count/gotblocked_challenge") == 1
    # the retry budget is Scrapy's: a second challenge gives up and passes through
    _, again = _response(200, NPM_CHALLENGE, {"cf-mitigated": "challenge"}, meta=retry.meta)
    assert mw.process_response(retry, again) is again


def test_retry_leaves_scrapys_own_codes_alone() -> None:
    _, mw = _setup({"GOTBLOCKED_RETRY": True})
    request, response = _response(429, b"", {"Retry-After": "5"})
    assert mw.process_response(request, response) is response  # RetryMiddleware's job


def test_retry_respects_dont_retry() -> None:
    _, mw = _setup({"GOTBLOCKED_RETRY": True})
    request, response = _response(
        200, NPM_CHALLENGE, {"cf-mitigated": "challenge"}, meta={"dont_retry": True}
    )
    assert mw.process_response(request, response) is response


def test_blocked_is_not_retried_but_can_be_dropped() -> None:
    _, mw = _setup({"GOTBLOCKED_RETRY": True, "GOTBLOCKED_DROP": ["blocked"]})
    request, response = _response(403, AKAMAI_DENIED, {"akamai-grn": "x"})
    with pytest.raises(IgnoreRequest, match="blocked"):
        mw.process_response(request, response)


def test_expect_json_per_request() -> None:
    _, mw = _setup()
    request, response = _response(200, HEALTHY, meta={"gotblocked_expect": "json"})
    mw.process_response(request, response)
    assert response.meta["gotblocked"].kind is Kind.BLOCKED


def test_settings() -> None:
    with pytest.raises(NotConfigured):
        _setup({"GOTBLOCKED_ENABLED": False})
    with pytest.raises(ValueError, match="GOTBLOCKED_DROP"):
        _setup({"GOTBLOCKED_DROP": ["nope"]})
