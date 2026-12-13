"""Layer 1: what the status code alone says."""

from __future__ import annotations

import datetime as dt

from gotblocked.verdict import Kind


def parse_retry_after(value: str | None, now: dt.datetime | None = None) -> float | None:
    """Seconds to wait, from a `Retry-After` value: delay-seconds or an HTTP-date."""
    if value is None:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    from email.utils import parsedate_to_datetime  # lazy: costs ~20 ms at import

    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=dt.UTC)
    now = now or dt.datetime.now(dt.UTC)
    return max(0.0, (when - now).total_seconds())


def status_kind(status: int, *, has_retry_after: bool) -> tuple[Kind, bool] | None:
    """(kind, retryable) for a failure status, or None when the status is a success.

    408, 429 and 5xx are retryable; other 4xx are not. 429, and 503 with a
    `Retry-After`, mean "slow down".
    """
    if status < 400:
        return None
    if status in (404, 410):
        return Kind.GONE, False
    if status == 429:
        return Kind.RATE_LIMITED, True
    if status == 503:
        return (Kind.RATE_LIMITED if has_retry_after else Kind.ERROR), True
    if status == 408:
        return Kind.ERROR, True
    if status in (401, 407):
        return Kind.LOGIN_WALL, False
    if status == 403:
        return Kind.BLOCKED, False
    if status >= 500:
        return Kind.ERROR, True
    return Kind.ERROR, False
