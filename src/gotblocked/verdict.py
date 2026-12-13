"""The public result types: `Verdict`, `Kind` and `Confidence`."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Kind(StrEnum):
    """What the response really is."""

    OK = "ok"
    """The page you asked for."""
    CHALLENGE = "challenge"
    """A check that can be passed (captcha, JS challenge). Back off and retry later."""
    BLOCKED = "blocked"
    """A refusal with nothing to pass ("Access Denied"). Retrying the same way won't help."""
    RATE_LIMITED = "rate_limited"
    """Too many requests. Slow down; honor `retry_after`."""
    SOFT_404 = "soft_404"
    """A "not found" page served with a success status."""
    JS_REQUIRED = "js_required"
    """An app shell that needs a browser to render. Retrying won't help."""
    LOGIN_WALL = "login_wall"
    """The content needs a login (or a redirect to a login page)."""
    EMPTY = "empty"
    """A success status with an empty body."""
    GONE = "gone"
    """404 or 410: the page doesn't exist. Don't retry."""
    ERROR = "error"
    """Another failure status with no block page: 5xx (retryable) or 4xx (not)."""


class Confidence(StrEnum):
    """How sure the verdict is."""

    HIGH = "high"
    """From the status code or a vendor rule that names the block page itself."""
    LOW = "low"
    """From a generic heuristic. Treat as a hint, not a fact."""


@dataclass(frozen=True, slots=True)
class Verdict:
    """The answer to "did I actually get the page?"."""

    kind: Kind
    vendor: str | None
    """The protection vendor whose block page this is ("cloudflare", "akamai", ...)."""
    retryable: bool
    """Whether trying again later (and slower) may succeed."""
    retry_after: float | None
    """Seconds to wait, from a `Retry-After` header."""
    evidence: tuple[str, ...]
    """What matched, e.g. ("rule:cloudflare-challenge",) or ("status:404",)."""
    confidence: Confidence

    @property
    def ok(self) -> bool:
        """True when the response is the page you asked for."""
        return self.kind is Kind.OK
