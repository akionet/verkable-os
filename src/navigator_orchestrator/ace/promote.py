"""The promotion check and the reviewable diff (ACE-001 A3).

Promotion is always human. This module only decides whether a candidate
playbook is worth a human's review, and writes the report they review:

- `proposed`: the candidate scored at least as well as the current playbook on
  the holdout overall, and no scope with enough holdout examples fell by more
  than the project allows;
- `rejected`: it did worse, with the numbers that show it;
- `report-only`: there is too little data (below the project's floor, or an
  empty holdout), or the candidate changes nothing.

Nothing here writes a live playbook. A `proposed` candidate becomes a pull
request a human merges (C1); `ace promote --check` is the gate before that PR.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from navigator_orchestrator.ace.ledger import verify_run
from navigator_orchestrator.ace.playbook import PlaybookError, parse_playbook

_EPSILON = 1e-9


class PromotionError(RuntimeError):
    """The run cannot be checked: missing, tampered with, or not a training run."""


def _rate(agreed: int, n: int) -> float | None:
    return round(agreed / n, 4) if n else None


def holdout_scores(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Agreement on the holdout; a failed call counts as a disagreement."""
    agreed = sum(1 for r in rows if r.get("agreed") and "error" not in r)
    per_scope: dict[str, dict[str, Any]] = {}
    for row in rows:
        for scope in row["scopes"]:
            entry = per_scope.setdefault(scope, {"n": 0, "agreed": 0})
            entry["n"] += 1
            entry["agreed"] += int(bool(row.get("agreed")) and "error" not in row)
    for entry in per_scope.values():
        entry["rate"] = _rate(entry["agreed"], entry["n"])
    return {
        "n": len(rows),
        "failed": sum(1 for r in rows if "error" in r),
        "agreed": agreed,
        "rate": _rate(agreed, len(rows)),
        "per_scope": dict(sorted(per_scope.items())),
    }


def compare_scopes(baseline: Mapping[str, Any], candidate: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for scope in sorted(set(baseline["per_scope"]) | set(candidate["per_scope"])):
        b = baseline["per_scope"].get(scope, {"n": 0, "agreed": 0, "rate": None})
        c = candidate["per_scope"].get(scope, {"n": 0, "agreed": 0, "rate": None})
        out[scope] = {
            "n": max(b["n"], c["n"]),
            "baseline_agreed": b["agreed"],
            "baseline_rate": b["rate"],
            "candidate_agreed": c["agreed"],
            "candidate_rate": c["rate"],
        }
    return out


def check(metrics: Mapping[str, Any], policy: Mapping[str, Any]) -> dict[str, Any]:
    """Decide `proposed`, `rejected` or `report-only`, with the reasons."""
    data = metrics["data"]
    floor = []
    if data["examples"] < policy["min_examples"]:
        floor.append(f"{data['examples']} examples (the floor is {policy['min_examples']})")
    if data["disagreed"] < policy["min_disagreed"]:
        floor.append(f"{data['disagreed']} disagreements (the floor is {policy['min_disagreed']})")
    if floor:
        return {"status": "report-only", "reasons": ["below the data floor: " + "; ".join(floor)]}
    if not metrics["changes"]:
        return {"status": "report-only", "reasons": ["the candidate makes no changes"]}
    baseline, candidate = metrics["baseline"], metrics["candidate"]
    if baseline["n"] == 0:
        return {"status": "report-only", "reasons": ["the holdout is empty: nothing to compare"]}

    reasons: list[str] = []
    rejected = False
    b_rate, c_rate = baseline["rate"], candidate["rate"]
    overall = f"holdout agreement {b_rate} -> {c_rate} (n={baseline['n']})"
    if c_rate < b_rate - _EPSILON:
        rejected = True
        reasons.append(f"{overall}: below the baseline")
    else:
        reasons.append(overall)
    for scope, entry in metrics["per_scope"].items():
        if entry["n"] < policy["min_scope_n"] or entry["baseline_rate"] is None:
            continue
        drop = entry["baseline_rate"] - (entry["candidate_rate"] or 0.0)
        if drop > policy["max_scope_drop"] + _EPSILON:
            rejected = True
            reasons.append(
                f"scope {scope}: {entry['baseline_rate']} -> {entry['candidate_rate']} "
                f"(n={entry['n']}) falls by more than {policy['max_scope_drop']}"
            )
    return {"status": "rejected" if rejected else "proposed", "reasons": reasons}


# --- the diff report ---------------------------------------------------------


def _by_id(items: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    return {item["id"]: item for item in items}


def _evidence(rule: Mapping[str, Any], base: Mapping[str, Any] | None = None) -> str:
    new = sorted(set(rule.get("evidence", ())) - set((base or {}).get("evidence", ())))
    return ", ".join(new) if new else "(none)"


def _kind(old: Mapping[str, Any], new: Mapping[str, Any]) -> str:
    return new["kind"] if old["kind"] == new["kind"] else f"{old['kind']} -> {new['kind']}"


def _fmt(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate:.2f}"


def render_diff(
    base: Mapping[str, Any],
    candidate: Mapping[str, Any],
    outcomes: Sequence[Mapping[str, Any]],
    metrics: Mapping[str, Any],
    run_id: str,
) -> str:
    """A human-readable account of what the candidate changes and why."""
    decision = metrics["promotion"]
    lines = [
        f"# Candidate playbook {candidate['workflow']}/{candidate['task']} "
        f"v{base['version']} -> v{candidate['version']}",
        "",
        f"Run `{run_id}`. Status: **{decision['status']}**.",
        "",
        *[f"- {reason}" for reason in decision["reasons"]],
        "",
        "Nothing is live until a human merges this playbook. Rules under a candidate scope are "
        "never selected until the scope is approved.",
        "",
        "## Holdout agreement",
        "",
        "| | n | agreed | rate |",
        "|---|---|---|---|",
    ]
    for name in ("baseline", "candidate"):
        part = metrics[name]
        lines.append(f"| {name} | {part['n']} | {part['agreed']} | {_fmt(part['rate'])} |")
    original = metrics["original"]
    lines.append(
        f"| production (recorded) | {original['n']} | {original['agreed']} | "
        f"{_fmt(original['rate'])} |"
    )
    if metrics["per_scope"]:
        lines += ["", "| scope | n | baseline | candidate |", "|---|---|---|---|"]
        for scope, entry in metrics["per_scope"].items():
            lines.append(
                f"| {scope} | {entry['n']} | {_fmt(entry['baseline_rate'])} | "
                f"{_fmt(entry['candidate_rate'])} |"
            )

    base_scopes, cand_scopes = _by_id(base["scopes"]), _by_id(candidate["scopes"])
    base_rules, cand_rules = _by_id(base["rules"]), _by_id(candidate["rules"])
    new_scopes = [s for sid, s in cand_scopes.items() if sid not in base_scopes]
    added = [r for rid, r in cand_rules.items() if rid not in base_rules]
    retired = [
        r
        for rid, r in cand_rules.items()
        if rid in base_rules and r["status"] == "retired" and base_rules[rid]["status"] != "retired"
    ]
    edited = [
        (base_rules[rid], r)
        for rid, r in cand_rules.items()
        if rid in base_rules
        and r["status"] != "retired"
        and (r["text"] != base_rules[rid]["text"] or r["kind"] != base_rules[rid]["kind"])
    ]
    countered = [
        (base_rules[rid], r)
        for rid, r in cand_rules.items()
        if rid in base_rules
        and (
            r.get("helpful", 0) != base_rules[rid].get("helpful", 0)
            or r.get("harmful", 0) != base_rules[rid].get("harmful", 0)
        )
    ]

    def section(title: str, body: list[str]) -> None:
        lines.extend(["", f"## {title}", ""])
        lines.extend(body or ["(none)"])

    section(
        "New scopes (candidate: each needs your approval)",
        [
            f"- `{s['id']}` under `{s['parent']}` when `{json.dumps(s['when'], sort_keys=True)}`"
            + (f": {s['description']}" if s.get("description") else "")
            for s in new_scopes
        ],
    )
    section(
        "Added rules",
        [
            f"- `{r['id']}` [{r['scope_id']}] ({r['kind']}) {r['text']}"
            f"{' Reason: ' + r['reason'] + '.' if r.get('reason') else ''} "
            f"Helpful {r.get('helpful', 0)}, harmful {r.get('harmful', 0)}. "
            f"Evidence: {_evidence(r)}"
            for r in added
        ],
    )
    section(
        "Edited rules",
        [
            f"- `{r['id']}` [{r['scope_id']}] ({_kind(old, r)}) "
            f'"{old["text"]}" -> "{r["text"]}". Evidence: {_evidence(r, old)}'
            for old, r in edited
        ],
    )
    section(
        "Retired rules",
        [
            f"- `{r['id']}` [{r['scope_id']}] {r['text']} Reason: {r.get('retired_reason', '')}. "
            f"Evidence: {_evidence(r, base_rules[r['id']])}"
            for r in retired
        ],
    )
    section(
        "Counter changes",
        [
            f"- `{r['id']}` helpful {old.get('helpful', 0)} -> {r.get('helpful', 0)}, "
            f"harmful {old.get('harmful', 0)} -> {r.get('harmful', 0)}. "
            f"Evidence: {_evidence(r, old)}"
            for old, r in countered
        ],
    )
    dropped = [o for o in outcomes if o["outcome"] == "dropped"]
    section(
        "Dropped operations (not applied)",
        [
            f"- {o['batch']}: `{json.dumps(o['op'], sort_keys=True, ensure_ascii=False)}`: "
            f"{o['detail']}"
            for o in dropped
        ],
    )
    return "\n".join(lines) + "\n"


# --- `ace promote --check` ------------------------------------------------------


def check_run(run_dir: Path) -> dict[str, Any]:
    """Re-check a training run from its ledger, as the gate before a promotion PR.

    The run must be intact (every file matches run.json), a training run, and
    its candidate must still parse. The decision is recomputed from the
    recorded metrics under the policy recorded *in the run*, so loosening the
    project's thresholds afterwards cannot promote an old candidate.
    """
    manifest_path = run_dir / "run.json"
    if not manifest_path.is_file():
        raise PromotionError(f"{run_dir} is not an ACE run (no run.json)")
    changed = verify_run(run_dir)
    if changed:
        raise PromotionError(f"run {run_dir.name} was modified after it was written: {changed}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("mode") != "train":
        raise PromotionError(f"run {run_dir.name} is a {manifest.get('mode')} run, not train")
    import yaml  # noqa: PLC0415 - only the check needs it here

    try:
        parse_playbook(yaml.safe_load((run_dir / "playbook.candidate.yaml").read_text("utf-8")))
    except PlaybookError as exc:
        raise PromotionError(f"the candidate playbook is not valid: {exc}") from exc
    metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    decision = check(metrics, manifest["policy"])
    return {
        "run_id": manifest["run_id"],
        "candidate_version": manifest["candidate"]["version"],
        "candidate_sha256": manifest["candidate"]["sha256"],
        **decision,
        "baseline_rate": metrics["baseline"]["rate"],
        "candidate_rate": metrics["candidate"]["rate"],
    }
