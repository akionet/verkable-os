"""ACE-001 A4-01: workflow projects are removable."""

from __future__ import annotations

import shutil
import tomllib
from pathlib import Path
from typing import Any

from pytest_bdd import given, scenarios, then, when

scenarios("ace-reference.feature")

REPO_ROOT = Path(__file__).resolve().parents[2]
SCANNED = ("src", "tests", "features", ".github")
SUFFIXES = {".py", ".toml", ".yaml", ".yml", ".feature", ".json"}
#: The removable-workflow guard names the sample in its own docs, and excludes itself the same way.
GUARD = REPO_ROOT / "tests" / "test_example_workflow_is_removable.py"
#: The one ACE test that looks in workflows/, by discovery and never by name.
DISCOVERY = REPO_ROOT / "tests" / "test_ace_projects.py"


def _ace_projects(workflows: Path) -> list[Path]:
    if not workflows.is_dir():
        return []
    return [
        manifest.parent
        for manifest in sorted(workflows.glob("*/navigator-orchestrator.toml"))
        if "ace" in tomllib.loads(manifest.read_text(encoding="utf-8"))
    ]


@given("a copy of the repository's workflows directory", target_fixture="case")
def copy(tmp_path: Path) -> dict[str, Any]:
    target = tmp_path / "workflows"
    shutil.copytree(REPO_ROOT / "workflows", target, ignore=shutil.ignore_patterns("runs"))
    names = sorted(p.name for p in target.iterdir() if p.is_dir())
    return {"workflows": target, "names": names, "ace_before": _ace_projects(target)}


@when("every workflow project is deleted from the copy")
def delete(case: dict[str, Any]) -> None:
    for project in case["workflows"].iterdir():
        if project.is_dir():
            shutil.rmtree(project)


@then("no ACE project is discovered and the project check has nothing to run")
def nothing(case: dict[str, Any]) -> None:
    # No "at least one project" check here: CI runs this with every project deleted.
    assert _ace_projects(case["workflows"]) == []


@then("no engine, test or CI file names any workflow project")
def unnamed(case: dict[str, Any]) -> None:
    offenders = []
    for entry in SCANNED:
        for path in (REPO_ROOT / entry).rglob("*"):
            if path == GUARD or "__pycache__" in path.parts:
                continue
            if not path.is_file() or path.suffix not in SUFFIXES:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            offenders += [f"{path.relative_to(REPO_ROOT)}: {n}" for n in case["names"] if n in text]
    assert offenders == []


@then("the ACE engine tests read only their own fixtures")
def own_fixtures() -> None:
    ace_tests = [
        *(REPO_ROOT / "tests").glob("test_ace_*.py"),
        *(REPO_ROOT / "features" / "steps").glob("test_ace_*.py"),
    ]
    readers = sorted(p.name for p in ace_tests if "workflows" in p.read_text(encoding="utf-8"))
    assert readers == sorted([DISCOVERY.name, Path(__file__).name])
