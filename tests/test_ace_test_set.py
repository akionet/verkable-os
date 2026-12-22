"""ACE-001 A6: the fixed test set (unit level) and its CLI."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from navigator_orchestrator.ace.dataset import Dataset, Example, Excluded
from navigator_orchestrator.ace.split import TestSetError, fixed_split, read_test_set
from navigator_orchestrator.sdk.cli import main

PROJECT = Path(__file__).parent / "fixtures" / "ace" / "project"


def _ex(i: str) -> Example:
    return Example(id=i, inputs={"t": i}, facts={}, human={"q": "a"})


def test_read_test_set_lines_and_json(tmp_path: Path) -> None:
    lines = tmp_path / "ids.txt"
    lines.write_text("# chosen 2026-12-22\nt02\n\n t05  # spot check\n", encoding="utf-8")
    assert read_test_set(lines) == ("t02", "t05")
    js = tmp_path / "ids.json"
    js.write_text('["t02", "t05"]', encoding="utf-8")
    assert read_test_set(js) == ("t02", "t05")
    js.write_text('["t02", 5]', encoding="utf-8")
    with pytest.raises(TestSetError, match="list of ids"):
        read_test_set(js)


def test_fixed_split_is_exact_and_refuses_gaps() -> None:
    examples = [_ex(i) for i in ("a", "b", "c", "d")]
    data = Dataset(examples=tuple(examples), excluded=(Excluded("e", "missing source"),))
    parts = fixed_split(data, examples, ["d", "b"])
    assert [e.id for e in parts.holdout] == ["b", "d"]
    assert [e.id for e in parts.train] == ["a", "c"]
    with pytest.raises(TestSetError, match="more than once"):
        fixed_split(data, examples, ["b", "b"])
    with pytest.raises(TestSetError, match="empty"):
        fixed_split(data, examples, [])
    with pytest.raises(TestSetError) as exc:
        fixed_split(data, examples, ["b", "e", "z"])
    assert "e (excluded: missing source)" in str(exc.value)
    assert "z (not in the dataset)" in str(exc.value)
    assert "2 of 3" in str(exc.value)


def test_cli_eval_with_test_set_and_playbook(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "project"
    shutil.copytree(PROJECT, root, ignore=shutil.ignore_patterns("runs"))
    ids = tmp_path / "test-set.txt"
    ids.write_text("t02\nt08\n", encoding="utf-8")
    other = tmp_path / "other.yaml"
    other.write_bytes((root / "ace" / "playbook.yaml").read_bytes())
    code = main(["ace", "eval", "--project", str(root), "--run-id", "cli", "--test-set", str(ids),
                 "--playbook", str(other)])  # fmt: skip
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["metrics"]["test"]["n"] == 2
    assert out["metrics"]["holdout"]["n"] == 2
    manifest = json.loads((root / "ace" / "runs" / "cli" / "run.json").read_text("utf-8"))
    assert manifest["playbook"]["path"] == "other.yaml"  # outside the project: the name only
    assert str(tmp_path) not in json.dumps(manifest)


def test_cli_refuses_a_missing_file_and_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "project"
    shutil.copytree(PROJECT, root, ignore=shutil.ignore_patterns("runs"))
    assert main(["ace", "eval", "--project", str(root), "--test-set", str(tmp_path / "nope")]) != 0
    assert "no such file" in capsys.readouterr().err
    ids = tmp_path / "ids.txt"
    ids.write_text("t02\n", encoding="utf-8")
    code = main(["ace", "eval", "--project", str(root), "--test-set", str(ids), "--limit", "3"])
    assert code != 0
    assert "would cut it" in capsys.readouterr().err


def test_without_a_test_set_nothing_changes(tmp_path: Path) -> None:
    """The existing goldens stay byte-identical: covered by test_ace_loop/test_ace_train."""
    root = tmp_path / "project"
    shutil.copytree(PROJECT, root, ignore=shutil.ignore_patterns("runs"))
    assert main(["ace", "eval", "--project", str(root), "--run-id", "plain"]) == 0
    manifest = json.loads((root / "ace" / "runs" / "plain" / "run.json").read_text("utf-8"))
    metrics = json.loads((root / "ace" / "runs" / "plain" / "metrics.json").read_text("utf-8"))
    assert "test_set" not in manifest and "test" not in metrics
