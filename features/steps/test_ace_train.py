"""ACE-001 A3 acceptance over the synthetic support-desk project."""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from pytest_bdd import given, scenarios, then, when

from navigator_orchestrator.ace.config import parse_ace
from navigator_orchestrator.ace.promote import check_run
from navigator_orchestrator.ace.runner import train
from navigator_orchestrator.sdk.project import load_project

scenarios("ace-train.feature")

PROJECT = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "ace" / "project"
FIXED = datetime(2026, 12, 21, 9, 30, tzinfo=UTC)
CHANGING_OPS = {"add", "edit", "retire", "merge", "tag"}


@given("a copy of the synthetic support-desk ACE project for training", target_fixture="case")
def project_copy(tmp_path: Path) -> dict[str, Any]:
    root = tmp_path / "project"
    shutil.copytree(PROJECT, root, ignore=shutil.ignore_patterns("runs"))
    return {"root": root, "before": (root / "ace" / "playbook.yaml").read_bytes()}


@when("the curator's new rule makes the generator worse on the holdout")
def worse(case: dict[str, Any]) -> None:
    path = case["root"] / "ace" / "fakes.json"
    fakes = json.loads(path.read_text(encoding="utf-8"))
    # t04 was right with the old playbook; shown the new outage rule R-9 it goes wrong,
    # and t12 no longer improves.
    fakes["generator"]["t04"] = {
        "$default": {"queue": "on-call", "reason": "scripted"},
        "$variants": [{"shown": ["R-9"], "answer": {"queue": "technical", "reason": "misled"}}],
    }
    fakes["generator"]["t12"] = {"queue": "technical", "reason": "scripted"}
    path.write_text(json.dumps(fakes), encoding="utf-8")


@when("training runs")
def run(case: dict[str, Any]) -> None:
    project = load_project(case["root"])
    config = parse_ace(project.root, project.ace)
    case["result"] = asyncio.run(train(config, run_id="bdd", clock=lambda: FIXED))
    case["trace"] = [
        json.loads(line)
        for line in (case["result"].path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    ]


@then("the run is marked rejected")
def rejected(case: dict[str, Any]) -> None:
    assert case["result"].status == "rejected"
    record = json.loads((case["result"].path / "run.json").read_text(encoding="utf-8"))
    assert record["promotion"] == "rejected"


@then("the reasons give the baseline and candidate holdout agreement")
def reasons(case: dict[str, Any]) -> None:
    metrics = case["result"].metrics
    assert (metrics["baseline"]["rate"], metrics["candidate"]["rate"]) == (0.75, 0.5)
    assert metrics["promotion"]["reasons"][0] == (
        "holdout agreement 0.75 -> 0.5 (n=4): below the baseline"
    )
    assert "**rejected**" in (case["result"].path / "diff.md").read_text(encoding="utf-8")


@then("promote --check refuses the candidate")
def refused(case: dict[str, Any]) -> None:
    assert check_run(case["result"].path)["status"] == "rejected"


@then("the project's playbook is unchanged")
def unchanged(case: dict[str, Any]) -> None:
    assert (case["root"] / "ace" / "playbook.yaml").read_bytes() == case["before"]


def _rules(path: Path) -> dict[str, dict[str, Any]]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {r["id"]: r for r in data["rules"]}


@then("every rule that differs from the base playbook was changed by an operation in the trace")
def changed_by_ops(case: dict[str, Any]) -> None:
    run_dir = case["result"].path
    base, cand = _rules(run_dir / "playbook.yaml"), _rules(run_dir / "playbook.candidate.yaml")
    changed = {rid for rid, rule in cand.items() if base.get(rid) != rule}
    assert changed, "the fixture run should change something"
    touched = {
        o["rule_id"]
        for row in case["trace"]
        if row["phase"] == "curate"
        for o in row["operations"]
        if o["outcome"] in {"applied", "dedup"} and o["op"]["op"] in CHANGING_OPS
        if not (o["op"]["op"] == "tag" and o["op"]["tag"] == "neutral")
    }
    assert changed == touched


@then("every changed rule cites training examples from its batch as evidence")
def evidence(case: dict[str, Any]) -> None:
    run_dir = case["result"].path
    base, cand = _rules(run_dir / "playbook.yaml"), _rules(run_dir / "playbook.candidate.yaml")
    dataset = json.loads((run_dir / "dataset.json").read_text(encoding="utf-8"))
    train_ids = {e["id"] for e in dataset["examples"] if e["split"] == "train"}
    for rid, rule in cand.items():
        if base.get(rid) == rule:
            continue
        new = set(rule["evidence"]) - set((base.get(rid) or {}).get("evidence", []))
        assert new, f"{rid} changed without new evidence"
        assert new <= train_ids, f"{rid} cites non-training examples {new - train_ids}"
    for row in case["trace"]:
        if row["phase"] == "curate":
            for o in row["operations"]:
                if o["outcome"] != "dropped":
                    assert set(o["op"]["evidence"]) <= set(row["examples"])


@then("operations the curator got wrong are dropped with a reason and change nothing")
def dropped(case: dict[str, Any]) -> None:
    drops = [
        o
        for row in case["trace"]
        if row["phase"] == "curate"
        for o in row["operations"]
        if o["outcome"] == "dropped"
    ]
    details = " | ".join(o["detail"] for o in drops)
    assert "unknown rule 'R-99'" in details
    assert "evidence must be training examples in this batch" in details
    assert "is retired" in details
    cand = _rules(case["result"].path / "playbook.candidate.yaml")
    assert "R-99" not in cand
    assert all("status page" not in r["text"] for r in cand.values())
