"""Every corpus fixture must be complete and well-formed.

Phase 2 adds the real check: `inspect()` returns each fixture's expected verdict,
and every rule matches its own challenge fixtures and no healthy fixture anywhere.
"""

import tomllib
from pathlib import Path
from typing import Any

import pytest

from gotblocked.capture import CATEGORIES, KINDS

CORPUS = Path(__file__).parent / "corpus"
META_SUFFIX = ".meta.toml"


def _metas() -> list[Path]:
    return sorted(CORPUS.glob(f"*/*/*{META_SUFFIX}"))


def _html_for(meta: Path) -> Path:
    return meta.with_name(meta.name.removesuffix(META_SUFFIX) + ".html")


def test_every_html_has_meta() -> None:
    for html in CORPUS.glob("*/*/*.html"):
        meta = html.with_name(html.stem + META_SUFFIX)
        assert meta.exists(), f"{html} has no {meta.name}"


@pytest.mark.parametrize("meta_path", _metas(), ids=lambda p: p.relative_to(CORPUS).as_posix())
def test_fixture_is_well_formed(meta_path: Path) -> None:
    vendor, category = meta_path.parent.parent.name, meta_path.parent.name
    assert category in CATEGORIES
    assert _html_for(meta_path).exists(), "missing .html"

    meta: dict[str, Any] = tomllib.loads(meta_path.read_text("utf-8"))
    assert isinstance(meta["source"]["url"], str)
    assert isinstance(meta["source"]["status"], int)

    expected: dict[str, Any] = meta["expected"]
    kind = expected["kind"]
    assert kind, "fill in [expected] kind"
    assert kind in KINDS
    assert (kind == "ok") == (category == "healthy")
    assert isinstance(expected["retryable"], bool)
    if category == "healthy" or vendor == "generic":
        assert expected["vendor"] == ""
    else:
        assert expected["vendor"] == vendor
