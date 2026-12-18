"""`inspect()`: the three layers, in order."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from gotblocked import heuristics
from gotblocked.engine import RETRYABLE_KINDS, first_match
from gotblocked.page import BodyLike, HeadersLike, Page
from gotblocked.status import parse_retry_after, status_kind
from gotblocked.verdict import Confidence, Kind, Verdict

if TYPE_CHECKING:
    from gotblocked.baseline import Baseline

Expect = Literal["html", "json"]


def inspect(
    status: int,
    headers: HeadersLike = None,
    body: BodyLike = None,
    *,
    url: str | None = None,
    requested_url: str | None = None,
    expect: Expect | None = None,
    baseline: Baseline | None = None,
) -> Verdict:
    """Tell whether a response is the page you asked for.

    `status`, `headers` and `body` come straight from your HTTP client: headers as
    a dict or a list of (name, value) pairs, body as str or bytes.

    Pass the final `url` (after redirects), and the `requested_url` if the client
    followed redirects, to catch being sent to a login page. Pass `expect="json"`
    for API calls: an HTML page where JSON was expected is then reported as a
    block, and JSON bodies are never read as block pages.

    Pass a `baseline` (see gotblocked.Baseline) to catch soft-404s: made-up or deleted
    URLs that answer 200 with a normal-looking page.

    Pure function: it never fetches, retries or waits.
    """
    if expect not in (None, "html", "json"):
        raise ValueError(f"expect must be 'html', 'json' or None, not {expect!r}")
    page = Page(status, headers, body, url, requested_url)
    retry_after = parse_retry_after(page.header("retry-after"))

    def verdict(
        kind: Kind,
        *evidence: str,
        vendor: str | None = None,
        retryable: bool | None = None,
        confidence: Confidence = Confidence.HIGH,
    ) -> Verdict:
        return Verdict(
            kind=kind,
            vendor=vendor,
            retryable=kind in RETRYABLE_KINDS if retryable is None else retryable,
            retry_after=retry_after,
            evidence=evidence,
            confidence=confidence,
        )

    # A JSON body is never read as a block page. What the body starts with decides,
    # since block pages are often sent with the endpoint's JSON content type.
    if expect == "json":
        json_body = not page.starts_like_html
    else:
        json_body = expect is None and page.is_json and not page.starts_like_html

    # Layer 2 first: a vendor page explains a 403 better than the status does.
    if not json_body and (rule := first_match(page)):
        return verdict(rule.kind, f"rule:{rule.id}", vendor=rule.vendor, retryable=rule.retryable)

    # Layer 1: the status code.
    if found := status_kind(status, has_retry_after=retry_after is not None):
        kind, retryable = found
        return verdict(kind, f"status:{status}", retryable=retryable)

    if expect == "json" and not json_body:
        return verdict(
            Kind.BLOCKED,
            "expect:json-got-html",
            retryable=True,
            confidence=Confidence.LOW,
        )
    # The site's own baseline, when given: does this look like its "missing" page (or,
    # for an API, its reply for an ID that doesn't exist)?
    if baseline is not None and (found := baseline.check(page)):
        kind, evidence, confidence = found
        return verdict(kind, evidence, confidence=confidence)

    if json_body:
        return verdict(Kind.OK, f"status:{status}", confidence=_status_confidence(status))

    # Layer 3: generic heuristics, low confidence.
    if found := heuristics.check(page):
        kind, evidence = found
        return verdict(kind, evidence, confidence=Confidence.LOW)

    return verdict(Kind.OK, f"status:{status}", confidence=_status_confidence(status))


def _status_confidence(status: int) -> Confidence:
    return Confidence.HIGH if 200 <= status < 300 else Confidence.LOW
