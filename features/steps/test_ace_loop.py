"""ACE-001 A2 acceptance over the synthetic support-desk project."""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pytest_bdd import given, scenarios, then, when

from navigator_orchestrator.ace.agents import ScriptedChatModel, default_factory
from navigator_orchestrator.ace.config import AgentConfig, parse_ace
from navigator_orchestrator.ace.dataset import Example
from navigator_orchestrator.ace.runner import evaluate
from navigator_orchestrator.sdk.project import load_project

scenarios("ace-loop.feature")

PROJECT = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "ace" / "project"
FIXED = datetime(2026, 12, 21, 9, 30, tzinfo=UTC)


def _run(root: Path, **kwargs: Any) -> Any:
    project = load_project(root)
    config = parse_ace(project.root, project.ace)
    return asyncio.run(evaluate(config, clock=lambda: FIXED, **kwargs))


@given("a copy of the synthetic support-desk ACE project", target_fixture="case")
def project_copy(tmp_path: Path) -> dict[str, Any]:
    root = tmp_path / "project"
    shutil.copytree(PROJECT, root, ignore=shutil.ignore_patterns("runs"))
    return {"root": root}


@when("the evaluation runs twice with the same seed, run id and clock")
def run_twice(case: dict[str, Any], tmp_path: Path) -> None:
    first = _run(case["root"], run_id="same")
    second_root = tmp_path / "second"
    shutil.copytree(case["root"], second_root, ignore=shutil.ignore_patterns("runs"))
    second = _run(second_root, run_id="same")
    case["dirs"] = (first.path, second.path)


@then("both run directories hold identical bytes")
def identical(case: dict[str, Any]) -> None:
    a, b = case["dirs"]
    files_a = sorted(p.relative_to(a) for p in a.rglob("*") if p.is_file())
    files_b = sorted(p.relative_to(b) for p in b.rglob("*") if p.is_file())
    assert files_a == files_b and files_a
    for rel in files_a:
        assert (a / rel).read_bytes() == (b / rel).read_bytes(), rel


@then("run.json lists the sha256 of every other file in the run")
def manifest_lists_all(case: dict[str, Any]) -> None:
    run_dir = case["dirs"][0]
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    others = {p.relative_to(run_dir).as_posix() for p in run_dir.rglob("*") if p.is_file()} - {
        "run.json"
    }
    assert set(record["files"]) == others


@when("one ticket file is edited after it was recorded")
def edit_ticket(case: dict[str, Any]) -> None:
    ticket = case["root"] / "data" / "tickets" / "t06.txt"
    ticket.write_bytes(ticket.read_bytes() + b"edited later\n")


@when("the evaluation runs")
def run_once(case: dict[str, Any]) -> None:
    case["result"] = _run(case["root"], run_id="edited")


@then("that example is listed as excluded for a sha256 mismatch")
def excluded(case: dict[str, Any]) -> None:
    doc = json.loads((case["result"].path / "dataset.json").read_text(encoding="utf-8"))
    assert {"id": "t06", "reason": "sha256 mismatch for data/tickets/t06.txt"} in doc["excluded"]


@then("it appears nowhere in the trace")
def not_traced(case: dict[str, Any]) -> None:
    trace = (case["result"].path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    assert all(json.loads(line)["example_id"] != "t06" for line in trace)


@when("the evaluation runs with an evaluator that records what it is shown")
def spy_run(case: dict[str, Any]) -> None:
    project = load_project(case["root"])
    config = parse_ace(project.root, project.ace)
    scripted = default_factory(config)
    seen: list[str] = []

    def spy(role: str, agent: AgentConfig, example: Example) -> ScriptedChatModel:
        if role == "evaluator":
            seen.append(example.id)
        model: ScriptedChatModel = scripted(role, agent, example)
        return model

    case["result"] = asyncio.run(evaluate(config, run_id="spy", factory=spy, clock=lambda: FIXED))
    case["seen"] = seen


@then("the evaluator saw only train examples")
def only_train(case: dict[str, Any]) -> None:
    doc = json.loads((case["result"].path / "dataset.json").read_text(encoding="utf-8"))
    holdout = {e["id"] for e in doc["examples"] if e["split"] == "holdout"}
    assert holdout and case["seen"]
    assert not holdout & set(case["seen"])


@then("every holdout example was scored by the generator")
def holdout_scored(case: dict[str, Any]) -> None:
    rows = [
        json.loads(line)
        for line in (case["result"].path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    held = [r for r in rows if r["split"] == "holdout"]
    assert held and all("output" in r and "reflection" not in r for r in held)
