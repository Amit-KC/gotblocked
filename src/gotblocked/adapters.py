"""Inspect response objects from httpx, requests, aiohttp and Scrapy directly.

    from gotblocked import inspect_response

    resp = httpx.get(url)                      # or requests.get(url)
    v = inspect_response(resp)

    async with session.get(url) as resp:       # aiohttp: the body is read for you
        v = await inspect_response_async(resp)

No HTTP library is imported: responses are recognized by their attributes, so
gotblocked keeps zero dependencies and costs nothing to import.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any, cast

from gotblocked.core import Expect, inspect
from gotblocked.page import Page
from gotblocked.verdict import Verdict

if TYPE_CHECKING:
    from gotblocked.baseline import Baseline


def inspect_response(
    response: object, *, expect: Expect | None = None, baseline: Baseline | None = None
) -> Verdict:
    """`inspect()` a response from httpx, requests, aiohttp (body already read) or Scrapy."""
    status, headers, body, url = _parts(response, _sync_body(response))
    requested = _requested_url(response)
    return inspect(
        status, headers, body, url=url, requested_url=requested, expect=expect, baseline=baseline
    )


def response_page(response: object) -> Page:
    """A response object as a Page, for building baselines."""
    status, headers, body, url = _parts(response, _sync_body(response))
    return Page(status, headers, body, url, _requested_url(response))


async def inspect_response_async(
    response: object, *, expect: Expect | None = None, baseline: Baseline | None = None
) -> Verdict:
    """Like `inspect_response`, but awaits the body of an aiohttp response first."""
    if _is_aiohttp(response):
        body = await cast(Any, response).read()
    else:
        body = _sync_body(response)
    status, headers, body, url = _parts(response, body)
    requested = _requested_url(response)
    return inspect(
        status, headers, body, url=url, requested_url=requested, expect=expect, baseline=baseline
    )


def _is_aiohttp(response: object) -> bool:
    return type(response).__module__.startswith("aiohttp")


def _sync_body(response: object) -> bytes:
    if _is_aiohttp(response):
        body = getattr(response, "_body", None)
        if isinstance(body, bytes):
            return body
        raise TypeError(
            "the aiohttp response body hasn't been read: use "
            "`await inspect_response_async(resp)`, or `await resp.read()` first"
        )
    for attr in ("body", "content"):  # Scrapy: .body; httpx and requests: .content
        try:
            value = getattr(response, attr, None)
        except Exception as err:  # httpx.ResponseNotRead on an unread stream
            raise TypeError(f"can't read the response body: {err}") from err
        if isinstance(value, bytes | bytearray):
            return bytes(value)
    raise TypeError(
        f"don't know how to read a {type(response).__name__}: pass status, headers and "
        "body to inspect() instead"
    )


def _parts(response: object, body: bytes) -> tuple[int, list[tuple[str, str]], bytes, str | None]:
    status = getattr(response, "status_code", None)  # httpx, requests
    if status is None:
        status = getattr(response, "status", None)  # aiohttp, Scrapy
    if not isinstance(status, int):
        raise TypeError(f"{type(response).__name__} has no integer status_code or status")
    url = getattr(response, "url", None)
    return status, _headers(getattr(response, "headers", None)), body, str(url) if url else None


def _requested_url(response: object) -> str | None:
    """The URL first requested, when the client followed redirects to get here."""
    history = getattr(response, "history", None)  # httpx, requests, aiohttp
    if isinstance(history, list | tuple) and history:
        first = getattr(cast(list[object], history)[0], "url", None)
        return str(first) if first else None
    meta = getattr(response, "meta", None)  # Scrapy keeps redirect_urls in the request meta
    if isinstance(meta, dict):
        redirects = cast(dict[str, object], meta).get("redirect_urls")
        if isinstance(redirects, list) and redirects:
            return str(cast(list[object], redirects)[0])
    return None


def _headers(headers: object) -> list[tuple[str, str]]:
    """(name, value) pairs from any library's header object.

    Scrapy stores bytes names and lists of bytes values; aiohttp repeats names.
    """
    if headers is None:
        return []
    items: Iterable[tuple[object, object]] = (
        cast(Mapping[object, object], headers).items()
        if isinstance(headers, Mapping)
        else cast(Iterable[tuple[object, object]], headers)
    )
    pairs: list[tuple[str, str]] = []
    for name, value in items:
        values = cast(list[object], value) if isinstance(value, list) else [value]
        pairs.extend((_text(name), _text(v)) for v in values)
    return pairs


def _text(value: object) -> str:
    return value.decode("latin-1") if isinstance(value, bytes) else str(value)
