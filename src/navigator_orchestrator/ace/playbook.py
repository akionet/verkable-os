"""Load and validate `verkable.ace-playbook/1` (ACE-001 A1).

A playbook is optional context learnt offline from human corrections: small
rules, each owned by a *scope* that says which cases it applies to. This module
only reads and checks one. Choosing the rules for a case is `select.py`; growing
the playbook is the curator's job (A3).

Validation has two layers, and both must pass before anything is selected:

1. the JSON Schema (shape), whose errors carry the JSON path of the failure;
2. the references the schema cannot express: unique ids, a `global` root,
   parents that exist and do not loop, and rules that name a real scope.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator, ValidationError

SCHEMA_ID = "verkable.ace-playbook/1"
ROOT_SCOPE = "global"

_SCHEMA_PATH = Path(__file__).parent / "schema" / "ace-playbook.v1.schema.json"


class PlaybookError(ValueError):
    """The playbook is not valid; `path` is the JSON path of the first failure."""

    def __init__(self, message: str, path: str = "$") -> None:
        super().__init__(f"{path}: {message}")
        self.path = path


@dataclass(frozen=True, slots=True)
class Scope:
    id: str
    parent: str | None = None
    when: Mapping[str, Any] | None = None
    description: str = ""
    status: str = "active"


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    scope_id: str
    kind: str
    text: str
    status: str
    reason: str = ""
    helpful: int = 0
    harmful: int = 0
    evidence: tuple[str, ...] = ()

    @property
    def net(self) -> int:
        return self.helpful - self.harmful


@dataclass(frozen=True, slots=True)
class Playbook:
    workflow: str
    task: str
    version: int
    scopes: Mapping[str, Scope]
    rules: tuple[Rule, ...]
    max_rules: int | None = None
    max_chars: int | None = None
    promoted_from_run: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    def depth(self, scope_id: str) -> int:
        """Distance from `global`; deeper means more specific."""
        depth, current = 0, self.scopes[scope_id]
        while current.parent is not None:
            depth += 1
            current = self.scopes[current.parent]
        return depth

    def ancestry(self, scope_id: str) -> list[Scope]:
        """The scope and its parents, most specific first."""
        chain, current = [], self.scopes[scope_id]
        while True:
            chain.append(current)
            if current.parent is None:
                return chain
            current = self.scopes[current.parent]


@cache
def schema() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    return loaded


def load_playbook(path: Path) -> Playbook:
    """Read a YAML (or JSON) playbook file and validate it."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except (OSError, yaml.YAMLError) as exc:
        raise PlaybookError(f"cannot read {path}: {exc}") from exc
    return parse_playbook(data)


def parse_playbook(data: Any) -> Playbook:
    """Validate a decoded playbook; raise `PlaybookError` on the first failure."""
    validator = Draft202012Validator(schema())
    errors = sorted(validator.iter_errors(data), key=_error_order)
    if errors:
        first = errors[0]
        raise PlaybookError(first.message, first.json_path)

    scopes = _scopes(data["scopes"])
    rules = _rules(data["rules"], scopes)
    budgets = data.get("select") or {}
    return Playbook(
        workflow=data["workflow"],
        task=data["task"],
        version=data["version"],
        scopes=scopes,
        rules=rules,
        max_rules=budgets.get("max_rules"),
        max_chars=budgets.get("max_chars"),
        promoted_from_run=data.get("promoted_from_run"),
        raw=data,
    )


def _error_order(error: ValidationError) -> tuple[tuple[tuple[int, int, str], ...], str]:
    """Report the earliest failure first, comparing indices as numbers."""
    parts = tuple((0, p, "") if isinstance(p, int) else (1, 0, str(p)) for p in error.absolute_path)
    return parts, error.message


def _scopes(raw: list[dict[str, Any]]) -> dict[str, Scope]:
    scopes: dict[str, Scope] = {}
    for index, item in enumerate(raw):
        where = f"$.scopes[{index}]"
        if item["id"] in scopes:
            raise PlaybookError(f"duplicate scope id {item['id']!r}", f"{where}.id")
        if item["id"] == ROOT_SCOPE and ("parent" in item or "when" in item):
            raise PlaybookError("the global scope has no parent and no predicate", where)
        if item["id"] != ROOT_SCOPE and "parent" not in item:
            raise PlaybookError(f"scope {item['id']!r} needs a parent", where)
        scopes[item["id"]] = Scope(
            id=item["id"],
            parent=item.get("parent"),
            when=item.get("when"),
            description=item.get("description", ""),
            status=item.get("status", "active"),
        )
    if ROOT_SCOPE not in scopes:
        raise PlaybookError("a playbook needs the root scope 'global'", "$.scopes")
    for index, scope in enumerate(scopes.values()):
        if scope.parent is not None and scope.parent not in scopes:
            raise PlaybookError(
                f"scope {scope.id!r} has unknown parent {scope.parent!r}",
                f"$.scopes[{index}].parent",
            )
    for index, scope in enumerate(scopes.values()):
        seen = {scope.id}
        current = scope
        while current.parent is not None:
            if current.parent in seen:
                raise PlaybookError(
                    f"scope {scope.id!r} has a parent loop", f"$.scopes[{index}].parent"
                )
            seen.add(current.parent)
            current = scopes[current.parent]
    return scopes


def _rules(raw: list[dict[str, Any]], scopes: Mapping[str, Scope]) -> tuple[Rule, ...]:
    seen: set[str] = set()
    rules = []
    for index, item in enumerate(raw):
        where = f"$.rules[{index}]"
        if item["id"] in seen:
            raise PlaybookError(f"duplicate rule id {item['id']!r}", f"{where}.id")
        seen.add(item["id"])
        if item["scope_id"] not in scopes:
            raise PlaybookError(
                f"rule {item['id']!r} names unknown scope {item['scope_id']!r}",
                f"{where}.scope_id",
            )
        rules.append(
            Rule(
                id=item["id"],
                scope_id=item["scope_id"],
                kind=item["kind"],
                text=item["text"],
                status=item["status"],
                reason=item.get("reason", ""),
                helpful=item.get("helpful", 0),
                harmful=item.get("harmful", 0),
                evidence=tuple(item.get("evidence", ())),
            )
        )
    return tuple(rules)
