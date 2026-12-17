"""The corpus is the spec: every fixture gets its expected verdict, and every rule
matches its own challenge fixtures and no healthy fixture anywhere.

A rule without a fixture can't be merged: `test_every_rule_has_a_fixture` fails.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from gotblocked import Kind, inspect
from gotblocked.capture import CATEGORIES, KINDS
from gotblocked.engine import RULES, Rule
from gotblocked.page import Page

CORPUS = Path(__file__).parent / "corpus"
META_SUFFIX = ".meta.toml"


@dataclass(frozen=True)
class Fixture:
    name: str
    vendor: str
    category: str
    meta: dict[str, Any]
    body: str

    @property
    def status(self) -> int:
        return int(self.meta["source"]["status"])

    @property
    def headers(self) -> dict[str, str]:
        return dict(self.meta.get("headers", {}))

    @property
    def url(self) -> str:
        source = self.meta["source"]
        return str(source.get("final_url", source["url"]))

    @property
    def requested_url(self) -> str:
        return str(self.meta["source"]["url"])

    def page(self) -> Page:
        return Page(self.status, self.headers, self.body, self.url, self.requested_url)


def _metas() -> list[Path]:
    return sorted(CORPUS.glob(f"*/*/*{META_SUFFIX}"))


@cache
def _fixtures() -> tuple[Fixture, ...]:
    out: list[Fixture] = []
    for meta_path in _metas():
        stem = meta_path.name.removesuffix(META_SUFFIX)
        out.append(
            Fixture(
                name=meta_path.relative_to(CORPUS).as_posix().removesuffix(META_SUFFIX),
                vendor=meta_path.parent.parent.name,
                category=meta_path.parent.name,
                meta=tomllib.loads(meta_path.read_text("utf-8")),
                body=meta_path.with_name(stem + ".html").read_text("utf-8"),
            )
        )
    return tuple(out)


def _ids(fixture: Fixture) -> str:
    return fixture.name


# ----------------------------------------------------------------- well-formed


def test_every_html_has_meta() -> None:
    for html in CORPUS.glob("*/*/*.html"):
        meta = html.with_name(html.stem + META_SUFFIX)
        assert meta.exists(), f"{html} has no {meta.name}"


@pytest.mark.parametrize("fx", _fixtures(), ids=_ids)
def test_fixture_is_well_formed(fx: Fixture) -> None:
    assert fx.category in CATEGORIES
    assert isinstance(fx.meta["source"]["url"], str)
    assert isinstance(fx.meta["source"]["status"], int)
    expected: dict[str, Any] = fx.meta["expected"]
    kind = expected["kind"]
    assert kind, "fill in [expected] kind"
    assert kind in KINDS
    assert (kind == "ok") == (fx.category == "healthy")
    assert isinstance(expected["retryable"], bool)
    if fx.category == "healthy" or fx.vendor == "generic":
        assert expected["vendor"] == ""
    else:
        assert expected["vendor"] == fx.vendor


# ----------------------------------------------------------------- verdicts


@pytest.mark.parametrize("fx", _fixtures(), ids=_ids)
def test_fixture_verdict(fx: Fixture) -> None:
    expected: dict[str, Any] = fx.meta["expected"]
    v = inspect(fx.status, fx.headers, fx.body, url=fx.url, requested_url=fx.requested_url)
    got = (v.kind.value, v.vendor or "", v.retryable)
    want = (expected["kind"], expected["vendor"], expected["retryable"])
    assert got == want, f"evidence: {v.evidence}"


# ----------------------------------------------------------------- rules


def _matches(rule: Rule) -> list[Fixture]:
    return [fx for fx in _fixtures() if rule.match(fx.page())]


@pytest.mark.parametrize("rule", RULES, ids=lambda r: r.id)
def test_rule_matches_no_healthy_fixture(rule: Rule) -> None:
    healthy = [fx.name for fx in _matches(rule) if fx.category == "healthy"]
    assert not healthy, f"{rule.id} matches healthy pages: {healthy}"


@pytest.mark.parametrize("rule", RULES, ids=lambda r: r.id)
def test_every_rule_has_a_fixture(rule: Rule) -> None:
    own_folder = rule.vendor or "generic"
    own = [fx for fx in _matches(rule) if fx.vendor == own_folder and fx.category == "challenge"]
    assert own, f"{rule.id} has no challenge fixture in tests/corpus/{own_folder}/"


@pytest.mark.parametrize(
    "fx",
    [fx for fx in _fixtures() if fx.category == "challenge" and fx.vendor != "generic"],
    ids=_ids,
)
def test_vendor_challenges_are_named_by_their_vendor(fx: Fixture) -> None:
    v = inspect(fx.status, fx.headers, fx.body, url=fx.url, requested_url=fx.requested_url)
    assert v.vendor == fx.vendor
    assert v.kind is not Kind.OK
