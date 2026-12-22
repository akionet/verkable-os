"""ACE-001 A5-01: image inputs, over a pictured copy of the support-desk project."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pytest_bdd import given, scenarios, then, when

from navigator_orchestrator.ace.config import parse_ace
from navigator_orchestrator.ace.runner import evaluate
from navigator_orchestrator.sdk.project import load_project

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from ace_pictured import pictured_project

scenarios("ace-images.feature")

FIXED = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)


@given("a copy of the support-desk ACE project with a screenshot per ticket", target_fixture="case")
def pictured(tmp_path: Path) -> dict[str, Any]:
    return {"root": pictured_project(tmp_path / "project"), "runs": 0}


@when("the evaluation runs")
def run(case: dict[str, Any]) -> None:
    project = load_project(case["root"])
    case["runs"] += 1
    case["result"] = asyncio.run(
        evaluate(
            parse_ace(project.root, project.ace),
            run_id=f"pictured-{case['runs']}",
            clock=lambda: FIXED,
        )
    )


def _trace(case: dict[str, Any]) -> list[dict[str, Any]]:
    lines = (case["result"].path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


@then("the generator answered t02 from its screenshot")
def answered_from_picture(case: dict[str, Any]) -> None:
    row = next(r for r in _trace(case) if r.get("example_id") == "t02")
    assert row["output"]["reason"] == "scripted: the screenshot"
    assert row["agreed"] is True  # blind, the scripted router says "sales"


@then("the ledger records each example's image hash and no image path")
def ledger_hashes(case: dict[str, Any]) -> None:
    run_dir = case["result"].path
    dataset = json.loads((run_dir / "dataset.json").read_text(encoding="utf-8"))
    assert all(len(e["images_sha256"]) == 1 for e in dataset["examples"])
    assert all("images_sha256" in r for r in _trace(case) if "example_id" in r)
    for path in run_dir.rglob("*"):
        if path.is_file():
            assert "screens/" not in path.read_text(encoding="utf-8", errors="ignore"), path


@when("one screenshot is edited after it was recorded")
def edit_screenshot(case: dict[str, Any]) -> None:
    (case["root"] / "data" / "screens" / "t05.png").write_bytes(b"a different picture")


@then("that example is listed as excluded for an image sha256 mismatch")
def excluded(case: dict[str, Any]) -> None:
    dataset = json.loads((case["result"].path / "dataset.json").read_text(encoding="utf-8"))
    reasons = {x["id"]: x["reason"] for x in dataset["excluded"]}
    assert reasons["t05"] == "sha256 mismatch for image data/screens/t05.png"
    assert all(r.get("example_id") != "t05" for r in _trace(case))
