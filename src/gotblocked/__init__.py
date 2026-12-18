"""Detect whether an HTTP response is the page you asked for, or a block page.

    from gotblocked import inspect

    v = inspect(resp.status_code, resp.headers, resp.text)
    if not v.ok:
        print(v.kind, v.vendor, v.retryable, v.evidence)

It detects and reports. It never fetches, retries or bypasses anything.
"""

from gotblocked.adapters import inspect_response, inspect_response_async
from gotblocked.baseline import Baseline, Fingerprint
from gotblocked.core import inspect
from gotblocked.verdict import Confidence, Kind, Verdict

__version__ = "0.1.7"  # the single source: hatchling reads it at build time

__all__ = [
    "Baseline",
    "Confidence",
    "Fingerprint",
    "Kind",
    "Verdict",
    "__version__",
    "inspect",
    "inspect_response",
    "inspect_response_async",
]
