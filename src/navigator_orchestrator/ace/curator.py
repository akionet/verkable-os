"""The curator's side of ACE: delta operations on a playbook (ACE-001 A3).

The curator never rewrites a playbook. It proposes **delta operations**
(`verkable.ace-delta/1`): `add`, `edit`, `retire`, `merge`, `propose_scope` and
`tag`. Each one is applied here, on its own and all or nothing:

1. it must match its definition in the delta schema;
2. every example id it cites as evidence must be a training example of the
   batch being curated (so holdout examples can never justify a change);
3. it must make sense against the playbook as it stands (the rule exists and is
   live, the scope exists, the merged rules share a scope, ...);
4. the playbook after it must still pass `parse_playbook`.

An operation that fails any check is dropped with its reason and the playbook
is left exactly as it was. `tag` operations are made by the harness from the
evaluator's rule tags, never taken from the curator, so a rule's helpful and
harmful counters count examples, not opinions about them.

A new rule whose text is close to a live rule in the same scope (token Jaccard
at or above the project's `dedup`) is not added: the existing rule gains the
evidence and one helpful count instead.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from navigator_orchestrator.ace.playbook import PlaybookError, parse_playbook

_DELTA = Path(__file__).parent / "schema" / "ace-delta.v1.schema.json"
_RULE_ID = re.compile(r"^R-(\d+)$")
_TOKEN = re.compile(r"[a-z0-9]+")

OPS = ("add", "edit", "retire", "merge", "propose_scope", "tag")


class DeltaError(ValueError):
    """The operation does not make sense against the playbook as it stands."""


@dataclass(frozen=True, slots=True)
class Outcome:
    """What happened to one operation: `applied`, `dedup` or `dropped`."""

    op: Mapping[str, Any]
    outcome: str
    detail: str = ""
    rule_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        record: dict[str, Any] = {"op": dict(self.op), "outcome": self.outcome}
        if self.detail:
            record["detail"] = self.detail
        if self.rule_id is not None:
            record["rule_id"] = self.rule_id
        return record


@cache
def delta_schema() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(_DELTA.read_text(encoding="utf-8"))
    return loaded


@cache
def _validator(op: str) -> Draft202012Validator:
    schema = delta_schema()
    return Draft202012Validator({"$ref": f"#/$defs/{op}", "$defs": schema["$defs"]})


def delta_problem(op: Any) -> str | None:
    """Why `op` breaks `verkable.ace-delta/1`, or None when it fits."""
    if not isinstance(op, dict):
        return "an operation is a JSON object"
    name = op.get("op")
    if name not in OPS:
        return f"unknown op {name!r}; expected one of {list(OPS)}"
    errors = sorted(_validator(name).iter_errors(op), key=lambda e: (e.json_path, e.message))
    if errors:
        return f"{errors[0].json_path}: {errors[0].message}"
    return None


def tokens(text: str) -> set[str]:
    return set(_TOKEN.findall(text.casefold()))


def jaccard(a: str, b: str) -> float:
    left, right = tokens(a), tokens(b)
    if not left and not right:
        return 1.0
    return len(left & right) / len(left | right)


def next_rule_id(rules: Iterable[Mapping[str, Any]]) -> str:
    """`R-<n+1>` after the highest `R-<n>`, keeping any zero padding in use."""
    numbers = [m.group(1) for r in rules if (m := _RULE_ID.match(str(r["id"])))]
    top = max((int(n) for n in numbers), default=0)
    width = max((len(n) for n in numbers), default=1)
    return f"R-{top + 1:0{width}d}"


def tags_from(reflections: Sequence[tuple[str, Mapping[str, Any]]]) -> list[dict[str, Any]]:
    """One `tag` operation per rule tag, citing the example it was judged on."""
    return [
        {"op": "tag", "rule_id": tag["rule_id"], "tag": tag["tag"], "evidence": [example_id]}
        for example_id, reflection in sorted(reflections, key=lambda item: item[0])
        for tag in sorted(reflection["rule_tags"], key=lambda t: (t["rule_id"], t["tag"]))
    ]


@dataclass(slots=True)
class Curation:
    """Applies operations to a playbook document, one at a time, all or nothing."""

    raw: dict[str, Any]
    version: int
    allowed_evidence: frozenset[str]
    dedup: float = 0.6
    outcomes: list[Outcome] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.raw = copy.deepcopy(self.raw)

    def apply_all(self, ops: Iterable[Any], *, source: str = "curator") -> list[Outcome]:
        return [self.apply(op, source=source) for op in ops]

    def apply(self, op: Any, *, source: str = "curator") -> Outcome:
        outcome = self._apply(op, source)
        self.outcomes.append(outcome)
        return outcome

    def _apply(self, op: Any, source: str) -> Outcome:
        problem = delta_problem(op)
        if problem is not None:
            return Outcome(op if isinstance(op, dict) else {"value": op}, "dropped", problem)
        if op["op"] == "tag" and source != "harness":
            return Outcome(op, "dropped", "tags come from the evaluator's rule tags, not curators")
        stray = sorted(e for e in op["evidence"] if e not in self.allowed_evidence)
        if stray:
            return Outcome(
                op, "dropped", f"evidence must be training examples in this batch; not {stray}"
            )
        trial = copy.deepcopy(self.raw)
        try:
            outcome, detail, rule_id = _HANDLERS[op["op"]](self, trial, op)
            parse_playbook(trial)
        except DeltaError as exc:
            return Outcome(op, "dropped", str(exc))
        except PlaybookError as exc:
            return Outcome(op, "dropped", f"would break the playbook: {exc}")
        self.raw = trial
        return Outcome(op, outcome, detail, rule_id)


# --- handlers: each edits `raw` in place and returns (outcome, detail, rule id) ---


def _rule(raw: Mapping[str, Any], rule_id: str) -> dict[str, Any]:
    for rule in raw["rules"]:
        if rule["id"] == rule_id:
            found: dict[str, Any] = rule
            return found
    raise DeltaError(f"unknown rule {rule_id!r}")


def _live(raw: Mapping[str, Any], rule_id: str) -> dict[str, Any]:
    rule = _rule(raw, rule_id)
    if rule["status"] == "retired":
        raise DeltaError(f"rule {rule_id!r} is retired")
    return rule


def _cite(rule: dict[str, Any], evidence: Iterable[str]) -> None:
    rule["evidence"] = sorted(set(rule.get("evidence", ())) | set(evidence))


def _scope_ids(raw: Mapping[str, Any]) -> set[str]:
    return {s["id"] for s in raw["scopes"]}


Handled = tuple[str, str, str | None]


def _add(cur: Curation, raw: dict[str, Any], op: Mapping[str, Any]) -> Handled:
    if op["scope_id"] not in _scope_ids(raw):
        raise DeltaError(f"unknown scope {op['scope_id']!r}; propose it first")
    for rule in raw["rules"]:
        if (
            rule["scope_id"] == op["scope_id"]
            and rule["status"] != "retired"
            and jaccard(rule["text"], op["text"]) >= cur.dedup
        ):
            rule["helpful"] = rule.get("helpful", 0) + 1
            _cite(rule, op["evidence"])
            rule["updated_in"] = cur.version
            return "dedup", f"close to {rule['id']}: counted as support, not added", rule["id"]
    rule_id = next_rule_id(raw["rules"])
    rule = {"id": rule_id, "scope_id": op["scope_id"], "kind": op["kind"], "text": op["text"]}
    if op.get("reason"):
        rule["reason"] = op["reason"]
    rule.update(
        {
            "status": "active",
            "helpful": 0,
            "harmful": 0,
            "evidence": sorted(set(op["evidence"])),
            "added_in": cur.version,
            "updated_in": cur.version,
        }
    )
    raw["rules"].append(rule)
    return "applied", "", rule_id


def _edit(cur: Curation, raw: dict[str, Any], op: Mapping[str, Any]) -> Handled:
    rule = _live(raw, op["rule_id"])
    for key in ("text", "kind", "reason"):
        if key in op:
            rule[key] = op[key]
    _cite(rule, op["evidence"])
    rule["updated_in"] = cur.version
    return "applied", "", rule["id"]


def _retire(cur: Curation, raw: dict[str, Any], op: Mapping[str, Any]) -> Handled:
    rule = _live(raw, op["rule_id"])
    rule["status"] = "retired"
    rule["retired_in"] = cur.version
    rule["retired_reason"] = op["reason"]
    _cite(rule, op["evidence"])
    return "applied", "", rule["id"]


def _merge(cur: Curation, raw: dict[str, Any], op: Mapping[str, Any]) -> Handled:
    rules = [_live(raw, rule_id) for rule_id in op["rule_ids"]]
    scopes = {r["scope_id"] for r in rules}
    if len(scopes) > 1:
        raise DeltaError(f"merged rules must share a scope; got {sorted(scopes)}")
    keep, *others = rules
    if "text" in op:
        keep["text"] = op["text"]
    if op.get("reason"):
        keep["reason"] = op["reason"]
    for other in others:
        keep["helpful"] = keep.get("helpful", 0) + other.get("helpful", 0)
        keep["harmful"] = keep.get("harmful", 0) + other.get("harmful", 0)
        _cite(keep, other.get("evidence", ()))
        other["status"] = "retired"
        other["retired_in"] = cur.version
        other["retired_reason"] = f"merged into {keep['id']}"
        _cite(other, op["evidence"])
    _cite(keep, op["evidence"])
    keep["updated_in"] = cur.version
    return "applied", f"retired {[o['id'] for o in others]}", keep["id"]


def _propose_scope(cur: Curation, raw: dict[str, Any], op: Mapping[str, Any]) -> Handled:
    del cur
    if op["id"] in _scope_ids(raw):
        raise DeltaError(f"scope {op['id']!r} already exists")
    if op["parent"] not in _scope_ids(raw):
        raise DeltaError(f"unknown parent scope {op['parent']!r}")
    scope: dict[str, Any] = {
        "id": op["id"],
        "parent": op["parent"],
        "status": "candidate",
        "when": op["when"],
    }
    if op.get("description"):
        scope["description"] = op["description"]
    raw["scopes"].append(scope)
    return "applied", "a candidate scope: no rule under it is selected until it is approved", None


def _tag(cur: Curation, raw: dict[str, Any], op: Mapping[str, Any]) -> Handled:
    rule = _rule(raw, op["rule_id"])
    if op["tag"] == "neutral":
        return "applied", "neutral: no counter changes", rule["id"]
    rule[op["tag"]] = rule.get(op["tag"], 0) + 1
    _cite(rule, op["evidence"])
    rule["updated_in"] = cur.version
    return "applied", "", rule["id"]


_HANDLERS = {
    "add": _add,
    "edit": _edit,
    "retire": _retire,
    "merge": _merge,
    "propose_scope": _propose_scope,
    "tag": _tag,
}


# --- what the curator is shown ------------------------------------------------


def _pretty(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2)


def curator_inputs(
    raw: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    facts: Mapping[str, Mapping[str, Any]],
    answer_field: str,
) -> dict[str, str]:
    """The curator's prompt values for one batch of training rows.

    `rows` are trace rows that carry a reflection; `facts` maps their example
    ids to facts. The playbook slice holds every scope (the curator needs the
    taxonomy to place a lesson) and the live rules of the scopes the batch
    touched, by match or by hint, with their ancestors.
    """
    parents = {s["id"]: s.get("parent") for s in raw["scopes"]}
    touched: set[str] = set()
    for row in rows:
        touched.update(row["scopes"])
        touched.update(
            lesson["scope_hint"]
            for lesson in row["reflection"]["lessons"]
            if lesson["scope_hint"] in parents
        )
    for scope_id in list(touched):
        current = parents.get(scope_id)
        while current is not None:
            touched.add(current)
            current = parents.get(current)

    reflections = [
        {
            "example_id": row["example_id"],
            "facts": facts[row["example_id"]],
            "answer": row["output"].get(answer_field),
            "human": row["human"],
            "agreed": row["agreed"],
            "rules_shown": row["rules"],
            "diagnosis": row["reflection"]["diagnosis"],
            "lessons": row["reflection"]["lessons"],
            "rule_tags": row["reflection"]["rule_tags"],
        }
        for row in sorted(rows, key=lambda r: r["example_id"])
    ]
    seen: dict[str, set[str]] = {}
    for example_id in sorted(facts):
        for name, value in facts[example_id].items():
            values = value if isinstance(value, list) else [value]
            seen.setdefault(name, set()).update(json.dumps(v, sort_keys=True) for v in values)
    playbook = {
        "scopes": raw["scopes"],
        "rules": [r for r in raw["rules"] if r["status"] != "retired" and r["scope_id"] in touched],
    }
    return {
        "reflections": _pretty(reflections),
        "playbook": _pretty(playbook),
        "facts": _pretty({k: [json.loads(v) for v in sorted(seen[k])] for k in sorted(seen)}),
    }
