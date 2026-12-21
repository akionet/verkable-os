"""Every ACE project under workflows/ trains to its own pinned golden run.

Projects are discovered, never named: a workflow directory is data the engine is
handed (see test_example_workflow_is_removable.py). Delete every project and
this module skips with an honest "nothing to check" (ACE-001 A4-01).

A project opts in by having an `[ace]` table. It must pin the result of one
hermetic training run under `ace/golden/`: the candidate playbook, the diff and
the metrics, byte for byte. Regenerate them with `ACE_UPDATE_GOLDEN=1` after a
deliberate change, and review the golden diff like code.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from navigator_orchestrator.ace.config import parse_ace
from navigator_orchestrator.ace.playbook import load_playbook
from navigator_orchestrator.ace.runner import evaluate, train
from navigator_orchestrator.sdk.project import load_project

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXED = datetime(2026, 12, 21, 9, 30, tzinfo=UTC)
GOLDEN_FILES = ("playbook.candidate.yaml", "diff.md", "metrics.json")


def ace_projects(workflows: Path) -> list[Path]:
    """Directories under `workflows` whose manifest has an `[ace]` table."""
    if not workflows.is_dir():
        return []
    found = []
    for manifest in sorted(workflows.glob("*/navigator-orchestrator.toml")):
        if "ace" in tomllib.loads(manifest.read_text(encoding="utf-8")):
            found.append(manifest.parent)
    return found


PROJECTS = ace_projects(REPO_ROOT / "workflows")


def _copy(project: Path, tmp_path: Path) -> Path:
    target = tmp_path / project.name
    shutil.copytree(project, target, ignore=shutil.ignore_patterns("runs", "__pycache__"))
    return target


def test_ace_projects_are_present_to_check() -> None:
    if not PROJECTS:
        pytest.skip("workflows/ has no ACE project, so there is nothing to check")


def test_discovery_finds_nothing_in_an_empty_workflows_directory(tmp_path: Path) -> None:
    assert ace_projects(tmp_path) == []
    assert ace_projects(tmp_path / "missing") == []


@pytest.mark.parametrize("project", PROJECTS, ids=lambda p: p.name)
def test_an_ace_project_trains_to_its_golden_run(project: Path, tmp_path: Path) -> None:
    root = _copy(project, tmp_path)
    loaded = load_project(root)
    config = parse_ace(loaded.root, loaded.ace)
    load_playbook(config.playbook)
    asyncio.run(evaluate(config, run_id="eval", clock=lambda: FIXED))
    result = asyncio.run(train(config, run_id="golden", clock=lambda: FIXED))

    golden = project / "ace" / "golden"
    if os.environ.get("ACE_UPDATE_GOLDEN"):
        golden.mkdir(parents=True, exist_ok=True)
        for name in GOLDEN_FILES:
            (golden / name).write_bytes((result.path / name).read_bytes())
    assert golden.is_dir(), f"{project.name} must pin a golden training run under ace/golden/"
    for name in GOLDEN_FILES:
        assert (result.path / name).read_bytes() == (golden / name).read_bytes(), name
