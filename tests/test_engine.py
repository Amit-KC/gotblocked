from pathlib import Path

import pytest

from gotblocked.engine import RULES, RuleError, load_rules, parse_rules
from gotblocked.page import Page
from gotblocked.verdict import Kind

VALID = """
[[rule]]
id = "x-challenge"
vendor = "x"
kind = "challenge"

[rule.match]
all = [
  { status_in = [403, 503] },
  { any = [ { body_contains = "x-captcha" }, { title_matches = "^verify" } ] },
  { none = [ { header_present = "x-healthy" } ] },
  { header_matches = ["server", "^x-edge"] },
]
"""


def _page(status: int = 403, headers: dict[str, str] | None = None, body: str = "") -> Page:
    return Page(status, {"Server": "X-Edge/1", **(headers or {})}, body, None)


def test_matchers_combine() -> None:
    (rule,) = parse_rules(VALID, "x.toml")
    assert (rule.vendor, rule.kind, rule.retryable) == ("x", Kind.CHALLENGE, True)
    assert rule.match(_page(body="<div id=x-captcha>"))
    assert rule.match(_page(body="<title>Verify you are human</title>"))  # case-insensitive
    assert not rule.match(_page(status=200, body="x-captcha"))
    assert not rule.match(_page(headers={"X-Healthy": "1"}, body="x-captcha"))
    assert not rule.match(Page(403, {"Server": "nginx"}, "x-captcha", None))


def test_defaults() -> None:
    (rule,) = parse_rules(
        '[[rule]]\nid = "b"\nkind = "blocked"\n[rule.match]\nbody_contains = "no"\n', "b.toml"
    )
    assert (rule.vendor, rule.retryable) == (None, False)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('[[rule]]\nkind = "challenge"\n[rule.match]\nbody_contains = "a"', "needs an id"),
        ('[[rule]]\nid = "a"\nkind = "nope"\n[rule.match]\nbody_contains = "a"', "kind must be"),
        ('[[rule]]\nid = "a"\nkind = "ok"\n[rule.match]\nbody_contains = "a"', "can't have kind"),
        ('[[rule]]\nid = "a"\nkind = "challenge"', "missing"),
        (
            '[[rule]]\nid = "a"\nkind = "challenge"\nextra = 1\n[rule.match]\nbody_contains = "a"',
            "unknown keys",
        ),
        (
            '[[rule]]\nid = "a"\nkind = "challenge"\n[rule.match]\nbody_regex = "a"',
            "unknown matcher",
        ),
        ('[[rule]]\nid = "a"\nkind = "challenge"\n[rule.match]\nall = []', "non-empty list"),
        (
            '[[rule]]\nid = "a"\nkind = "challenge"\n[rule.match]\nbody_contains = ""',
            "non-empty string",
        ),
        ('[[rule]]\nid = "a"\nkind = "challenge"\n[rule.match]\ntitle_matches = "("', "bad regex"),
        (
            '[[rule]]\nid = "a"\nkind = "challenge"\n[rule.match]\nheader_matches = ["a"]',
            "[name, regex]",
        ),
        (
            '[[rule]]\nid = "a"\nkind = "challenge"\n[rule.match]\nstatus_in = ["403"]',
            "status codes",
        ),
        (
            '[[rule]]\nid = "a"\nkind = "challenge"\n'
            '[rule.match]\nbody_contains = "a"\ntitle_matches = "b"',
            "exactly one key",
        ),
        (
            '[[rule]]\nid = "a"\nkind = "challenge"\nretryable = "yes"\n'
            '[rule.match]\nbody_contains = "a"',
            "retryable",
        ),
        ("[settings]\nx = 1", "unknown top-level"),
        ("[[rule]\n", "x.toml"),
    ],
)
def test_invalid_rules_are_rejected(text: str, message: str) -> None:
    with pytest.raises(RuleError, match=message):
        parse_rules(text, "x.toml")


def test_generic_rules_load_last_and_ids_are_unique(tmp_path: Path) -> None:
    rule = '[[rule]]\nid = "{id}"\nkind = "challenge"\n[rule.match]\nbody_contains = "a"\n'
    (tmp_path / "generic.toml").write_text(rule.format(id="g"))
    (tmp_path / "zeta.toml").write_text(rule.format(id="z"))
    assert [r.id for r in load_rules(tmp_path.iterdir())] == ["z", "g"]
    (tmp_path / "alpha.toml").write_text(rule.format(id="z"))
    with pytest.raises(RuleError, match="duplicate"):
        load_rules(tmp_path.iterdir())


def test_builtin_rules_load() -> None:
    assert RULES
    assert RULES[-1].vendor is None  # generic rules come last
    assert all(rule.kind is not Kind.OK for rule in RULES)
