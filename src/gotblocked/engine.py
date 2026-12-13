"""Layer 2: vendor challenge rules, loaded from `rules/*.toml` and compiled at import.

A rule names a *challenge or block page*, never mere vendor presence: vendor scripts
and headers (cf-ray, _pxAppId, baxia) are on healthy pages too.

    [[rule]]
    id = "cloudflare-challenge"
    vendor = "cloudflare"          # "" for a site's own page (generic.toml)
    kind = "challenge"             # any Kind except "ok"
    retryable = true               # optional; defaults by kind
    description = "..."

    [rule.match]
    all = [
      { body_contains = "/cdn-cgi/challenge-platform/" },
      { title_matches = "^Just a moment" },
    ]

Matchers: body_contains (exact text, after decoding numeric references like &#46;), title_matches
(regex, case-insensitive), header_present (name), header_matches ([name, regex],
case-insensitive), status_in ([codes]); combined with all / any / none. Every
matcher added is permanent, so the set stays small.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from importlib.resources import files
from importlib.resources.abc import Traversable
from typing import Any, cast

from gotblocked.page import Page
from gotblocked.verdict import Kind

Condition = Callable[[Page], bool]

RETRYABLE_KINDS = frozenset({Kind.CHALLENGE, Kind.RATE_LIMITED, Kind.EMPTY})
"""Kinds that are retryable unless a rule says otherwise."""


class RuleError(ValueError):
    """A rule file is invalid."""


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    vendor: str | None
    kind: Kind
    retryable: bool
    description: str
    match: Condition
    source: str


def _compile(cond: object, where: str) -> Condition:
    if not isinstance(cond, dict) or len(cast(dict[str, Any], cond)) != 1:
        raise RuleError(f"{where}: a condition is a table with exactly one key, got {cond!r}")
    ((key, arg),) = cast(dict[str, Any], cond).items()

    if key in ("all", "any", "none"):
        if not isinstance(arg, list) or not arg:
            raise RuleError(f"{where}: {key!r} needs a non-empty list of conditions")
        subs = [_compile(c, where) for c in cast(list[object], arg)]
        if key == "all":
            return lambda p: all(s(p) for s in subs)
        if key == "any":
            return lambda p: any(s(p) for s in subs)
        return lambda p: not any(s(p) for s in subs)

    if key == "body_contains":
        text = _string(arg, key, where)
        return lambda p: text in p.text
    if key == "title_matches":
        pattern = _regex(arg, key, where)
        return lambda p: pattern.search(p.title) is not None
    if key == "header_present":
        name = _string(arg, key, where).lower()
        return lambda p: name in p.headers
    if key == "header_matches":
        if not (isinstance(arg, list) and len(pair := cast(list[object], arg)) == 2):
            raise RuleError(f"{where}: header_matches needs [name, regex]")
        name = _string(pair[0], key, where).lower()
        pattern = _regex(pair[1], key, where)
        return lambda p: (v := p.headers.get(name)) is not None and pattern.search(v) is not None
    if key == "status_in":
        items = cast(list[object], arg) if isinstance(arg, list) else []
        if not items or not all(isinstance(s, int) for s in items):
            raise RuleError(f"{where}: status_in needs a list of status codes")
        codes = frozenset(cast(list[int], items))
        return lambda p: p.status in codes
    raise RuleError(f"{where}: unknown matcher {key!r}")


def _string(value: object, key: str, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise RuleError(f"{where}: {key} needs a non-empty string")
    return value


def _regex(value: object, key: str, where: str) -> re.Pattern[str]:
    try:
        return re.compile(_string(value, key, where), re.I)
    except re.error as err:
        raise RuleError(f"{where}: bad regex for {key}: {err}") from err


_RULE_KEYS = frozenset({"id", "vendor", "kind", "retryable", "description", "match"})


def parse_rules(text: str, source: str) -> list[Rule]:
    """Parse one rule file's TOML text."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        raise RuleError(f"{source}: {err}") from err
    extra = set(data) - {"rule"}
    if extra:
        raise RuleError(f"{source}: unknown top-level keys {sorted(extra)}")
    rules: list[Rule] = []
    for raw in data.get("rule", []):
        rule_id = raw.get("id")
        where = f"{source}: rule {rule_id!r}"
        if not isinstance(rule_id, str) or not rule_id:
            raise RuleError(f"{source}: every rule needs an id")
        if unknown := set(raw) - _RULE_KEYS:
            raise RuleError(f"{where}: unknown keys {sorted(unknown)}")
        try:
            kind = Kind(raw.get("kind"))
        except ValueError:
            raise RuleError(f"{where}: kind must be one of {[k.value for k in Kind]}") from None
        if kind is Kind.OK:
            raise RuleError(f"{where}: a rule can't have kind 'ok'")
        vendor = raw.get("vendor", "")
        if not isinstance(vendor, str):
            raise RuleError(f"{where}: vendor must be a string")
        retryable = raw.get("retryable", kind in RETRYABLE_KINDS)
        if not isinstance(retryable, bool):
            raise RuleError(f"{where}: retryable must be true or false")
        if "match" not in raw:
            raise RuleError(f"{where}: missing [rule.match]")
        rules.append(
            Rule(
                id=rule_id,
                vendor=vendor or None,
                kind=kind,
                retryable=retryable,
                description=str(raw.get("description", "")),
                match=_compile(raw["match"], where),
                source=source,
            )
        )
    return rules


def load_rules(sources: Iterable[Traversable]) -> tuple[Rule, ...]:
    """Load rule files. Vendor files come first; `generic.toml` (sites' own pages) last."""
    ordered = sorted(sources, key=lambda f: (f.name == "generic.toml", f.name))
    rules: list[Rule] = []
    seen: set[str] = set()
    for source in ordered:
        for rule in parse_rules(source.read_text(encoding="utf-8"), source.name):
            if rule.id in seen:
                raise RuleError(f"{source.name}: duplicate rule id {rule.id!r}")
            seen.add(rule.id)
            rules.append(rule)
    return tuple(rules)


def builtin_rule_files() -> list[Traversable]:
    folder = files("gotblocked") / "rules"
    return [f for f in folder.iterdir() if f.name.endswith(".toml")]


RULES: tuple[Rule, ...] = load_rules(builtin_rule_files())


def first_match(page: Page, rules: Iterable[Rule] = RULES) -> Rule | None:
    for rule in rules:
        if rule.match(page):
            return rule
    return None
