"""ACE-001 A5: image inputs (unit level). The acceptance scenario is features/ace-images.feature."""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ace_pictured import pictured_project
from navigator_orchestrator.ace.agents import resolve_scripted
from navigator_orchestrator.ace.config import AceConfigError, parse_ace
from navigator_orchestrator.ace.dataset import collect
from navigator_orchestrator.ace.runner import evaluate
from navigator_orchestrator.sdk.context import human_message
from navigator_orchestrator.sdk.project import load_project

FIXED = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)


def _config(root: Path):  # type: ignore[no-untyped-def]
    project = load_project(root)
    return parse_ace(project.root, project.ace)


def _evaluate(root: Path, run_id: str = "r"):  # type: ignore[no-untyped-def]
    return asyncio.run(evaluate(_config(root), run_id=run_id, clock=lambda: FIXED))


def test_text_only_messages_are_unchanged() -> None:
    assert human_message("hello").content == "hello"


def test_images_follow_the_text_as_standard_blocks() -> None:
    message = human_message("look", [("image/png", b"\x89PNG")])
    assert message.content == [
        {"type": "text", "text": "look"},
        {
            "type": "image",
            "base64": base64.b64encode(b"\x89PNG").decode(),
            "mime_type": "image/png",
        },
    ]


def test_scripted_variants_can_key_on_images() -> None:
    answer = {"$default": "blind", "$variants": [{"images": True, "answer": "seen"}]}
    assert resolve_scripted(answer, [human_message("x")]) == "blind"
    assert resolve_scripted(answer, [human_message("x", [("image/png", b"p")])]) == "seen"
    assert resolve_scripted({"$default": 1, "$variants": [{"shown": ["R-1"], "answer": 2}]},
                            [human_message("[R-1]", [("image/png", b"p")])]) == 2  # fmt: skip


@pytest.mark.parametrize("blind", [("generator",), ("evaluator",), ("generator", "evaluator")])
def test_a_model_that_would_not_see_the_pictures_fails_before_any_call(
    tmp_path: Path, blind: tuple[str, ...]
) -> None:
    sees = tuple(r for r in ("generator", "evaluator") if r not in blind)
    root = pictured_project(tmp_path / "p", images_on=sees)
    with pytest.raises(AceConfigError, match=r"12 example\(s\) carry images.*images: true"):
        _evaluate(root)
    assert not (root / "ace" / "runs").exists()  # nothing was written, nothing was called


def test_the_curator_takes_no_images(tmp_path: Path) -> None:
    root = pictured_project(tmp_path / "p")
    curator = root / "ace" / "agents" / "curator.yaml"
    curator.write_text(curator.read_text(encoding="utf-8") + "images: true\n", encoding="utf-8")
    with pytest.raises(AceConfigError, match="curator never sees examples"):
        _config(root)


def test_images_must_be_a_boolean(tmp_path: Path) -> None:
    root = pictured_project(tmp_path / "p", images_on=())
    agent = root / "ace" / "agents" / "generator.yaml"
    agent.write_text(agent.read_text(encoding="utf-8") + "images: yes please\n", encoding="utf-8")
    with pytest.raises(AceConfigError, match="images must be true or false"):
        _config(root)


def test_unsupported_and_missing_images_are_excluded(tmp_path: Path) -> None:
    root = pictured_project(tmp_path / "p")
    config = _config(root)
    from navigator_orchestrator.ace.config import load_adapter  # noqa: PLC0415

    items = list(load_adapter(config)(config.root))
    items[0]["images"] = [{"path": "data/screens/t01.bmp", "sha256": "0" * 64}]
    items[1]["images"] = [{"path": "data/screens/gone.png", "sha256": "0" * 64}]
    data = collect(items, config.root, config.answer_field)
    reasons = {x.id: x.reason for x in data.excluded}
    assert reasons["t01"].startswith("unsupported image type data/screens/t01.bmp")
    assert reasons["t02"] == "missing image data/screens/gone.png"
    t03 = next(e for e in data.examples if e.id == "t03")
    assert t03.images[0].media_type == "image/png" and t03.images_sha256 == [t03.images[0].sha256]


def test_an_image_swapped_after_verification_fails_that_example(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = pictured_project(tmp_path / "p")
    from navigator_orchestrator.ace import runner  # noqa: PLC0415

    real = runner.collect

    def collect_then_swap(*args, **kwargs):  # type: ignore[no-untyped-def]
        dataset = real(*args, **kwargs)
        (root / "data" / "screens" / "t02.png").write_bytes(b"swapped after verification")
        return dataset

    monkeypatch.setattr(runner, "collect", collect_then_swap)
    result = _evaluate(root)
    rows = [json.loads(x) for x in (result.path / "trace.jsonl").read_text("utf-8").splitlines()]
    t02 = next(r for r in rows if r.get("example_id") == "t02")
    assert "image t02.png changed after it was verified" in t02["error"]


def test_text_only_projects_record_no_image_fields(tmp_path: Path) -> None:
    import shutil  # noqa: PLC0415

    from ace_pictured import FIXTURE  # noqa: PLC0415

    root = tmp_path / "plain"
    shutil.copytree(FIXTURE, root, ignore=shutil.ignore_patterns("runs"))
    result = _evaluate(root)
    assert "images_sha256" not in (result.path / "dataset.json").read_text(encoding="utf-8")
    assert "images_sha256" not in (result.path / "trace.jsonl").read_text(encoding="utf-8")
