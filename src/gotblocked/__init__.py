"""Detect whether an HTTP response is the page you asked for, or a block page.

    from gotblocked import inspect

    v = inspect(resp.status_code, resp.headers, resp.text)
    if not v.ok:
        print(v.kind, v.vendor, v.retryable, v.evidence)

It detects and reports. It never fetches, retries or bypasses anything.
"""

from importlib.metadata import PackageNotFoundError, version

from gotblocked.core import inspect
from gotblocked.verdict import Confidence, Kind, Verdict

try:
    __version__ = version("gotblocked")
except PackageNotFoundError:  # pragma: no cover - running from a source tree without install
    __version__ = "0.0.0"

__all__ = ["Confidence", "Kind", "Verdict", "__version__", "inspect"]
