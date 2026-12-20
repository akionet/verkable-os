"""Choose a playbook's rules for one case (ACE-001 A1).

A case is described by *facts*: a flat mapping of names to scalars or lists
(`{"area": "billing", "tags": ["refund"]}`). A scope matches when its own
predicate and every ancestor's predicate hold; `global` always matches. The
selection is the `active` rules of the matched scopes that are themselves
active, most specific scope first, then by net helpfulness, then by id, so the
same facts always give the same list.

Budgets cut from the least specific end: the general rules are dropped before
the specific ones.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from navigator_orchestrator.ace.playbook import Playbook, Rule, Scope

_COMBINATORS = ("all", "any", "not")


@dataclass(frozen=True, slots=True)
class Selection:
    playbook: Playbook
    scopes: tuple[str, ...]
    rules: tuple[Rule, ...]
    dropped: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "playbook": {
                "workflow": self.playbook.workflow,
                "task": self.playbook.task,
                "version": self.playbook.version,
            },
            "scopes": list(self.scopes),
            "rules": [
                {"id": r.id, "scope_id": r.scope_id, "kind": r.kind, "text": r.text}
                for r in self.rules
            ],
            "dropped_by_budget": list(self.dropped),
        }


def _key(value: Any) -> tuple[str, Any] | None:
    """A comparable, hashable form of a scalar; `None` for anything else.

    Tagged by kind so `True` never equals `1`, and strings compare without
    case. Facts come from adapters and LLM extraction, so a list or object
    where a scalar was expected must fail the test, never raise.
    """
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int | float):
        return ("num", value)
    if isinstance(value, str):
        return ("str", value.casefold())
    return None


def _keys(value: Any) -> set[tuple[str, Any]]:
    items = value if isinstance(value, list | tuple | set | frozenset) else [value]
    return {k for k in map(_key, items) if k is not None}


def _test(fact: Any, test: Any) -> bool:
    if not isinstance(test, Mapping):
        test = {"eq": test}
    ((op, expected),) = test.items()
    if op == "contains":
        target = _key(expected)
        return target is not None and target in _keys(fact)
    fact_key = _key(fact)
    if fact_key is None:  # eq and in compare one scalar
        return False
    if op == "eq":
        return fact_key == _key(expected)
    if op == "in":
        return fact_key in _keys(expected)
    raise ValueError(f"unknown predicate test {op!r}")  # pragma: no cover - schema forbids it


def matches(predicate: Mapping[str, Any] | None, facts: Mapping[str, Any]) -> bool:
    """Evaluate a predicate over facts. A missing fact never satisfies a test."""
    if predicate is None:
        return True
    for key, value in predicate.items():
        if key == "all":
            ok = all(matches(p, facts) for p in value)
        elif key == "any":
            ok = any(matches(p, facts) for p in value)
        elif key == "not":
            ok = not matches(value, facts)
        else:
            ok = _test(facts.get(key), value)
        if not ok:
            return False
    return True


def _in_scope(playbook: Playbook, scope: Scope, facts: Mapping[str, Any]) -> bool:
    return all(s.status == "active" and matches(s.when, facts) for s in playbook.ancestry(scope.id))


def matched_scopes(playbook: Playbook, facts: Mapping[str, Any]) -> list[str]:
    """Matched scope ids, most specific first (ties by id)."""
    found = [s.id for s in playbook.scopes.values() if _in_scope(playbook, s, facts)]
    return sorted(found, key=lambda sid: (-playbook.depth(sid), sid))


def select(
    playbook: Playbook,
    facts: Mapping[str, Any],
    *,
    max_rules: int | None = None,
    max_chars: int | None = None,
) -> Selection:
    """The active rules for these facts, within the budgets.

    A caller's budget can only tighten the playbook's own.
    """
    scopes = matched_scopes(playbook, facts)
    depth = {sid: playbook.depth(sid) for sid in scopes}
    ranked = sorted(
        (r for r in playbook.rules if r.status == "active" and r.scope_id in depth),
        key=lambda r: (-depth[r.scope_id], -r.net, r.id),
    )
    limit_rules = _tighter(playbook.max_rules, max_rules)
    limit_chars = _tighter(playbook.max_chars, max_chars)

    kept: list[Rule] = []
    dropped: list[str] = []
    used = 0
    for rule in ranked:
        over_count = limit_rules is not None and len(kept) >= limit_rules
        over_chars = limit_chars is not None and used + len(rule.text) > limit_chars
        if over_count or over_chars or dropped:
            dropped.append(rule.id)
            continue
        kept.append(rule)
        used += len(rule.text)
    return Selection(playbook, tuple(scopes), tuple(kept), tuple(dropped))


def _tighter(own: int | None, caller: int | None) -> int | None:
    if own is None:
        return caller
    if caller is None:
        return own
    return min(own, caller)
