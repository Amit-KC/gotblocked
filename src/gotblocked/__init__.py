"""Detect whether an HTTP response is the page you asked for, or a block page."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("gotblocked")
except PackageNotFoundError:  # pragma: no cover - running from a source tree without install
    __version__ = "0.0.0"

__all__ = ["__version__"]
