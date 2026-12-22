"""ACE-001 A6-01: a fixed test set over the synthetic support-desk project."""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pytest_bdd import given, scenarios, then, when

from navigator_orchestrator.ace.config import AceConfigError, parse_ace, with_playbook
from navigator_orchestrator.ace.runner import evaluate, train
from navigator_orchestrator.sdk.project import load_project

scenarios("ace-test-set.feature")

PROJECT = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "ace" / "project"
FIXED = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def _config(case: dict[str, Any]):  # type: ignore[no-untyped-def]
    project = load_project(case["root"])
    return parse_ace(project.root, project.ace)


def _trace(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (path / "trace.jsonl").read_text("utf-8").splitlines()]


@given("a copy of the synthetic support-desk ACE project for a test set", target_fixture="case")
def project_copy(tmp_path: Path) -> dict[str, Any]:
    root = tmp_path / "project"
    shutil.copytree(PROJECT, root, ignore=shutil.ignore_patterns("runs"))
    return {"root": root}


@given("a test set of t02, t05, t08 and t11")
def chosen_test_set(case: dict[str, Any]) -> None:
    case["test_set"] = ("t02", "t05", "t08", "t11")


@when("training runs with the test set")
def run_train(case: dict[str, Any]) -> None:
    case["train"] = asyncio.run(
        train(_config(case), run_id="fixed", test_set=case["test_set"], clock=lambda: FIXED)
    )


@then("no test-set example reached the evaluator or the curator")
def never_trained(case: dict[str, Any]) -> None:
    rows = _trace(case["train"].path)
    held = set(case["test_set"])
    for row in rows:
        if row.get("phase") == "train":
            assert row["example_id"] not in held
        if row.get("phase") == "curate":
            assert held.isdisjoint(row["examples"])
        if "reflection" in row:
            assert row["example_id"] not in held


@then("the promotion check was scored on exactly the test set")
def scored_on_test(case: dict[str, Any]) -> None:
    rows = _trace(case["train"].path)
    for phase in ("baseline", "candidate"):
        ids = sorted(r["example_id"] for r in rows if r.get("phase") == phase)
        assert ids == list(case["test_set"]), phase
    manifest = json.loads((case["train"].path / "run.json").read_text("utf-8"))
    assert manifest["test_set"]["n"] == 4
    assert manifest["dataset"]["holdout"] == 4


@when("the project's playbook and the run's candidate are each evaluated on the test set")
def eval_both(case: dict[str, Any]) -> None:
    config = _config(case)
    candidate = with_playbook(config, case["train"].path / "playbook.candidate.yaml")
    case["evals"] = [
        asyncio.run(evaluate(cfg, run_id=name, test_set=case["test_set"], clock=lambda: FIXED))
        for name, cfg in (("current", config), ("candidate", candidate))
    ]


@then("both evaluations ran only the test-set examples")
def only_test(case: dict[str, Any]) -> None:
    for result in case["evals"]:
        ids = sorted(r["example_id"] for r in _trace(result.path) if "example_id" in r)
        assert ids == list(case["test_set"])
        assert all("reflection" not in r for r in _trace(result.path))


@then("each records the same test-set hash and a table of human against generator answers")
def same_hash(case: dict[str, Any]) -> None:
    tests = [r.metrics["test"] for r in case["evals"]]
    assert tests[0]["sha256"] == tests[1]["sha256"] and tests[0]["n"] == 4
    for test in tests:
        assert sum(sum(row.values()) for row in test["answers"].values()) == 4
    current, candidate = case["evals"]
    assert current.metrics["playbook_version"] != candidate.metrics["playbook_version"]


@when("the test set names an example the dataset excluded", target_fixture="refusal")
def tampered(case: dict[str, Any]) -> AceConfigError:
    ticket = case["root"] / "data" / "tickets" / "t05.txt"
    ticket.write_text(ticket.read_text("utf-8") + "edited\n", encoding="utf-8")
    calls_before = len(list((case["root"] / "ace" / "runs").glob("*")))
    with pytest.raises(AceConfigError) as exc:
        asyncio.run(evaluate(_config(case), run_id="refused", test_set=case["test_set"]))
    assert len(list((case["root"] / "ace" / "runs").glob("*"))) == calls_before
    return exc.value


@then("the evaluation refuses before any model call, naming that example and why")
def refused(refusal: AceConfigError) -> None:
    text = str(refusal)
    assert "t05 (excluded: sha256 mismatch" in text
    assert "never shrinks silently" in text
