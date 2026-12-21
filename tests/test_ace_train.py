"""ACE-001 A3: delta operations, the curator loop, the promotion check and `ace train`."""

from __future__ import annotations

import asyncio
import copy
import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from langchain_core.runnables import RunnableLambda

from navigator_orchestrator.ace.agents import default_factory, resolve_scripted
from navigator_orchestrator.ace.config import (
    AceConfig,
    AceConfigError,
    AgentConfig,
    parse_ace,
    with_model,
)
from navigator_orchestrator.ace.curator import (
    Curation,
    curator_inputs,
    delta_problem,
    jaccard,
    next_rule_id,
    tags_from,
)
from navigator_orchestrator.ace.dataset import Example
from navigator_orchestrator.ace.ledger import verify_run
from navigator_orchestrator.ace.promote import PromotionError, check, check_run
from navigator_orchestrator.ace.runner import evaluate, train
from navigator_orchestrator.sdk.cli import main
from navigator_orchestrator.sdk.project import load_project

FIXTURES = Path(__file__).parent / "fixtures" / "ace"
PROJECT = FIXTURES / "project"
GOLDEN = FIXTURES / "golden" / "train"
FIXED = datetime(2026, 12, 21, 9, 30, tzinfo=UTC)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    target = tmp_path / "project"
    shutil.copytree(PROJECT, target, ignore=shutil.ignore_patterns("runs"))
    return target


def _config(root: Path) -> AceConfig:
    project = load_project(root)
    return parse_ace(project.root, project.ace)


def _raw() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(
        (PROJECT / "ace" / "playbook.yaml").read_text(encoding="utf-8")
    )
    return loaded


def _fakes(root: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((root / "ace" / "fakes.json").read_text(encoding="utf-8"))
    return loaded


def _save_fakes(root: Path, fakes: dict[str, Any]) -> None:
    (root / "ace" / "fakes.json").write_text(json.dumps(fakes), encoding="utf-8")


def _curation(**kwargs: Any) -> Curation:
    return Curation(_raw(), version=4, allowed_evidence=frozenset({"t01", "t02", "t05"}), **kwargs)


def _rule(cur: Curation, rule_id: str) -> dict[str, Any]:
    found: dict[str, Any] = next(r for r in cur.raw["rules"] if r["id"] == rule_id)
    return found


def _train(root: Path, **kwargs: Any) -> Any:
    return asyncio.run(train(_config(root), clock=lambda: FIXED, **kwargs))


def _trace(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line) for line in (path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    ]


# --- delta contract ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("op", "message"),
    [
        ("add", "an operation is a JSON object"),
        ({"op": "rewrite", "evidence": ["t01"]}, "unknown op 'rewrite'"),
        ({"op": "add", "scope_id": "billing", "kind": "prefer", "text": "x"}, "'evidence'"),
        (
            {"op": "add", "scope_id": "billing", "kind": "prefer", "text": "x", "evidence": []},
            "should be non-empty",
        ),
        ({"op": "edit", "rule_id": "R-2", "evidence": ["t01"]}, "is not valid under any"),
        ({"op": "merge", "rule_ids": ["R-2"], "evidence": ["t01"]}, "is too short"),
        (
            {"op": "retire", "rule_id": "R-2", "reason": "x", "evidence": ["t01"], "why": 1},
            "Additional properties",
        ),
    ],
)
def test_malformed_deltas_are_named(op: Any, message: str) -> None:
    problem = delta_problem(op)
    assert problem is not None and message in problem


def test_a_well_formed_delta_passes() -> None:
    assert (
        delta_problem({"op": "tag", "rule_id": "R-2", "tag": "helpful", "evidence": ["t1"]}) is None
    )


# --- applying operations ------------------------------------------------------------


def test_add_mints_the_next_id_as_an_active_rule() -> None:
    cur = _curation()
    out = cur.apply(
        {"op": "add", "scope_id": "billing", "kind": "check", "text": "Ask for the invoice number.",
         "evidence": ["t02", "t01"]}
    )  # fmt: skip
    assert (out.outcome, out.rule_id) == ("applied", "R-9")
    rule = _rule(cur, "R-9")
    assert rule["status"] == "active" and rule["evidence"] == ["t01", "t02"]
    assert rule["added_in"] == rule["updated_in"] == 4


def test_next_rule_id_keeps_padding() -> None:
    assert next_rule_id([{"id": "R-0012"}, {"id": "R-0003"}, {"id": "custom"}]) == "R-0013"
    assert next_rule_id([]) == "R-1"


def test_a_near_duplicate_add_supports_the_existing_rule() -> None:
    cur = _curation()
    out = cur.apply(
        {"op": "add", "scope_id": "billing", "kind": "prefer",
         "text": "Route invoice questions to the billing queue, not general support!",
         "evidence": ["t05"]}
    )  # fmt: skip
    assert (out.outcome, out.rule_id) == ("dedup", "R-2")
    rule = _rule(cur, "R-2")
    assert rule["helpful"] == 7 and rule["evidence"] == ["t05"]
    assert len(cur.raw["rules"]) == len(_raw()["rules"])


def test_dedup_is_per_scope_and_ignores_retired_rules() -> None:
    cur = _curation()
    other_scope = cur.apply(
        {"op": "add", "scope_id": "outages", "kind": "prefer",
         "text": "Route invoice questions to the billing queue, not general support.",
         "evidence": ["t05"]}
    )  # fmt: skip
    retired_text = cur.apply(
        {"op": "add", "scope_id": "billing", "kind": "context",
         "text": "An earlier rule that the curator retired.", "evidence": ["t05"]}
    )  # fmt: skip
    assert other_scope.outcome == "applied" and retired_text.outcome == "applied"


def test_jaccard() -> None:
    assert jaccard("Route to billing.", "route TO billing") == 1.0
    assert jaccard("", "") == 1.0
    assert jaccard("a b", "c d") == 0.0


def test_edit_retire_and_merge() -> None:
    cur = _curation()
    assert (
        cur.apply({"op": "edit", "rule_id": "R-3", "kind": "avoid", "evidence": ["t01"]}).outcome
        == "applied"
    )
    assert _rule(cur, "R-3")["kind"] == "avoid" and _rule(cur, "R-3")["updated_in"] == 4
    out = cur.apply({"op": "retire", "rule_id": "R-7", "reason": "obsolete", "evidence": ["t05"]})
    assert out.outcome == "applied"
    assert _rule(cur, "R-7")["status"] == "retired" and _rule(cur, "R-7")["retired_in"] == 4
    merged = cur.apply(
        {"op": "merge", "rule_ids": ["R-3", "R-4"], "text": "Check the window; promise nothing.",
         "evidence": ["t02"]}
    )  # fmt: skip
    assert (merged.outcome, merged.rule_id) == ("applied", "R-3")
    keep, gone = _rule(cur, "R-3"), _rule(cur, "R-4")
    assert keep["helpful"] == 8 and keep["text"] == "Check the window; promise nothing."
    assert set(keep["evidence"]) >= {"ex-004", "ex-009", "t01", "t02"}
    assert gone["status"] == "retired" and gone["retired_reason"] == "merged into R-3"


@pytest.mark.parametrize(
    ("op", "detail"),
    [
        ({"op": "edit", "rule_id": "R-99", "text": "x", "evidence": ["t01"]}, "unknown rule"),
        ({"op": "edit", "rule_id": "R-5", "text": "x", "evidence": ["t01"]}, "is retired"),
        ({"op": "add", "scope_id": "nowhere", "kind": "prefer", "text": "x", "evidence": ["t01"]},
         "propose it first"),
        ({"op": "merge", "rule_ids": ["R-2", "R-7"], "evidence": ["t01"]}, "share a scope"),
        ({"op": "propose_scope", "id": "billing", "parent": "global", "when": {"a": 1},
          "evidence": ["t01"]}, "already exists"),
        ({"op": "propose_scope", "id": "new", "parent": "nowhere", "when": {"a": 1},
          "evidence": ["t01"]}, "unknown parent"),
        ({"op": "propose_scope", "id": "new", "parent": "global", "when": {"a": {"regex": "x"}},
          "evidence": ["t01"]}, "would break the playbook"),
        ({"op": "add", "scope_id": "billing", "kind": "prefer", "text": "x",
          "evidence": ["t12"]}, "evidence must be training examples in this batch"),
        ({"op": "tag", "rule_id": "R-2", "tag": "helpful", "evidence": ["t01"]},
         "tags come from the evaluator"),
    ],
)  # fmt: skip
def test_a_bad_operation_is_dropped_and_changes_nothing(op: dict[str, Any], detail: str) -> None:
    cur = _curation()
    before = copy.deepcopy(cur.raw)
    out = cur.apply(op)
    assert out.outcome == "dropped" and detail in out.detail
    assert cur.raw == before


def test_propose_scope_lands_as_a_candidate() -> None:
    cur = _curation()
    out = cur.apply(
        {"op": "propose_scope", "id": "sales", "parent": "global", "when": {"area": "sales"},
         "description": "Sales tickets", "evidence": ["t01"]}
    )  # fmt: skip
    assert out.outcome == "applied"
    scope = next(s for s in cur.raw["scopes"] if s["id"] == "sales")
    assert scope["status"] == "candidate"


def test_harness_tags_count_examples() -> None:
    ops = tags_from(
        [("t02", {"rule_tags": [{"rule_id": "R-2", "tag": "harmful"}]}),
         ("t01", {"rule_tags": [{"rule_id": "R-2", "tag": "helpful"},
                                {"rule_id": "R-1", "tag": "neutral"}]})]
    )  # fmt: skip
    assert [o["evidence"] for o in ops] == [["t01"], ["t01"], ["t02"]]
    cur = _curation()
    cur.apply_all(ops, source="harness")
    assert (_rule(cur, "R-2")["helpful"], _rule(cur, "R-2")["harmful"]) == (7, 2)
    assert _rule(cur, "R-1")["helpful"] == 4  # neutral changes nothing


def test_the_curator_sees_its_batch_and_the_relevant_rules() -> None:
    rows = [
        {"example_id": "t05", "scopes": ["outages", "global"], "rules": ["R-7", "R-1"],
         "output": {"queue": "technical"}, "human": "on-call", "agreed": False,
         "reflection": {"diagnosis": "d", "rule_tags": [],
                        "lessons": [{"text": "x", "kind": "prefer", "scope_hint": "billing"}]}},
    ]  # fmt: skip
    values = curator_inputs(
        _raw(), rows, {"t05": {"area": "technical", "tags": ["outage"]}}, "queue"
    )
    shown = {r["id"] for r in json.loads(values["playbook"])["rules"]}
    assert shown == {"R-1", "R-2", "R-7"}  # matched outages, hinted billing, their root
    assert json.loads(values["facts"]) == {"area": ["technical"], "tags": ["outage"]}
    assert json.loads(values["reflections"])[0]["human"] == "on-call"


def test_scripted_answers_can_depend_on_the_rules_shown() -> None:
    answer = {"$default": 1, "$variants": [{"shown": ["R-9", "R-2"], "answer": 2}]}
    assert resolve_scripted(answer, "rules: [R-9] [R-2]") == 2
    assert resolve_scripted(answer, "rules: [R-9]") == 1
    assert resolve_scripted({"queue": "x"}, "anything") == {"queue": "x"}


# --- the promotion check ----------------------------------------------------------------

POLICY = {"min_scope_n": 3, "max_scope_drop": 0.1, "min_examples": 0, "min_disagreed": 0}


def _metrics(base: float, cand: float, per_scope: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "data": {"examples": 12, "disagreed": 6},
        "changes": True,
        "baseline": {"n": 4, "rate": base},
        "candidate": {"n": 4, "rate": cand},
        "per_scope": per_scope or {},
    }


def test_check_proposes_an_equal_or_better_candidate() -> None:
    assert check(_metrics(0.75, 0.75), POLICY)["status"] == "proposed"
    assert check(_metrics(0.75, 1.0), POLICY)["status"] == "proposed"


def test_check_rejects_a_worse_candidate_with_the_numbers() -> None:
    decision = check(_metrics(0.75, 0.5), POLICY)
    assert decision["status"] == "rejected"
    assert decision["reasons"] == ["holdout agreement 0.75 -> 0.5 (n=4): below the baseline"]


def test_check_rejects_a_scope_that_falls_too_far() -> None:
    scopes = {
        "billing": {"n": 3, "baseline_rate": 1.0, "candidate_rate": 0.6667},
        "tiny": {"n": 2, "baseline_rate": 1.0, "candidate_rate": 0.0},
    }
    decision = check(_metrics(0.75, 0.8, scopes), POLICY)
    assert decision["status"] == "rejected"
    assert any("scope billing" in r for r in decision["reasons"])
    assert not any("tiny" in r for r in decision["reasons"])  # below min_scope_n


def test_check_is_report_only_below_the_floor_or_without_changes() -> None:
    floor = {**POLICY, "min_examples": 20, "min_disagreed": 5}
    decision = check(_metrics(0.5, 1.0), floor)
    assert decision["status"] == "report-only" and "12 examples" in decision["reasons"][0]
    assert check({**_metrics(0.5, 1.0), "changes": False}, POLICY)["status"] == "report-only"
    empty = {**_metrics(0.5, 1.0), "baseline": {"n": 0, "rate": None}}
    assert check(empty, POLICY)["reasons"] == ["the holdout is empty: nothing to compare"]


# --- config ---------------------------------------------------------------------------


def test_train_settings_parse_and_are_checked(root: Path) -> None:
    config = _config(root)
    assert "curator" in config.agents and config.epochs == 1 and config.batch_size == 4
    manifest = root / "navigator-orchestrator.toml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "batch_size = 0\n", "utf-8")
    with pytest.raises(AceConfigError, match="batch_size must be an integer >= 1"):
        _config(root)


def test_train_needs_a_curator(root: Path) -> None:
    (root / "ace" / "agents" / "curator.yaml").unlink()
    config = _config(root)
    assert "curator" not in config.agents
    asyncio.run(evaluate(config, run_id="still-evals", clock=lambda: FIXED))
    with pytest.raises(AceConfigError, match="needs a curator agent"):
        asyncio.run(train(config, clock=lambda: FIXED))


# --- the training run -----------------------------------------------------------------


def test_train_writes_a_proposed_candidate_and_never_touches_the_playbook(root: Path) -> None:
    before = (root / "ace" / "playbook.yaml").read_bytes()
    result = _train(root, run_id="t")
    assert result.status == "proposed"
    assert (root / "ace" / "playbook.yaml").read_bytes() == before
    assert verify_run(result.path) == []
    names = {p.name for p in result.path.iterdir()}
    assert {"playbook.candidate.yaml", "diff.md", "metrics.json", "trace.jsonl"} <= names
    record = json.loads((result.path / "run.json").read_text(encoding="utf-8"))
    assert record["mode"] == "train" and record["promotion"] == "proposed"
    assert record["candidate"]["version"] == 4
    assert record["agents"]["curator"]["prompt"] == "curate-route@1"
    candidate = yaml.safe_load((result.path / "playbook.candidate.yaml").read_text("utf-8"))
    assert candidate["version"] == 4 and candidate["promoted_from_run"] == "t"


def test_rules_learnt_in_one_batch_are_used_in_the_next(root: Path) -> None:
    fakes = _fakes(root)
    fakes["curator"]["e1-b1"]["operations"].append(
        {"op": "add", "scope_id": "global", "kind": "context", "text": "Say which product.",
         "evidence": ["t06"]}
    )  # fmt: skip
    _save_fakes(root, fakes)
    rows = _trace(_train(root, run_id="next").path)
    first = next(r for r in rows if r["phase"] == "train" and r["example_id"] == "t06")
    later = next(r for r in rows if r["phase"] == "train" and r["example_id"] == "t11")
    assert (first["batch"], later["batch"]) == ("e1-b1", "e1-b2")
    assert "R-10" not in first["rules"] and "R-10" in later["rules"]


def test_a_curator_failure_is_recorded_and_tags_still_apply(root: Path) -> None:
    fakes = _fakes(root)
    del fakes["curator"]["e1-b2"]
    _save_fakes(root, fakes)
    result = _train(root, run_id="cf")
    curate = [r for r in _trace(result.path) if r["phase"] == "curate"]
    assert "no scripted curator answer for e1-b2" in curate[1]["error"]
    assert any(o["op"]["op"] == "tag" for o in curate[1]["operations"])
    assert result.metrics["train"]["curator_failures"] == 1


def test_epochs_and_batch_size_override_the_project(root: Path) -> None:
    result = _train(root, run_id="ep", epochs=2, batch_size=8)
    assert result.metrics["train"]["epochs"] == 2 and result.metrics["train"]["batches"] == 2
    assert result.metrics["train"]["rows"] == 16
    record = json.loads((result.path / "run.json").read_text(encoding="utf-8"))
    assert record["train"] == {"epochs": 2, "batch_size": 8, "dedup": 0.6}


@pytest.mark.parametrize("override", [{"epochs": 0}, {"batch_size": -1}])
def test_bad_overrides_are_refused(root: Path, override: dict[str, int]) -> None:
    with pytest.raises(AceConfigError, match="must be at least 1"):
        _train(root, **override)


def test_eval_ignores_a_broken_curator(root: Path) -> None:
    (root / "ace" / "agents" / "curator.yaml").write_text(
        "role: curator\nprompt: missing@9\n", encoding="utf-8"
    )
    asyncio.run(evaluate(_config(root), run_id="ok", clock=lambda: FIXED))


def test_the_data_floor_makes_a_run_report_only(root: Path) -> None:
    manifest = root / "navigator-orchestrator.toml"
    text = manifest.read_text(encoding="utf-8")
    manifest.write_text(text + "min_examples = 20\nmin_disagreed = 5\n", encoding="utf-8")
    result = _train(root, run_id="floor")
    assert result.status == "report-only"
    assert "12 examples (the floor is 20)" in result.metrics["promotion"]["reasons"][0]


def test_the_golden_run_is_pinned(root: Path) -> None:
    """The synthetic project's training run, byte for byte. A curator change shows here."""
    result = _train(root, run_id="golden")
    produced = {
        name: (result.path / name).read_text(encoding="utf-8")
        for name in ("playbook.candidate.yaml", "diff.md", "metrics.json")
    }
    if os.environ.get("ACE_UPDATE_GOLDEN"):
        GOLDEN.mkdir(parents=True, exist_ok=True)
        for name, text in produced.items():
            (GOLDEN / name).write_bytes(text.encode("utf-8"))
    for name, text in produced.items():
        assert text == (GOLDEN / name).read_bytes().decode("utf-8"), name


def test_the_curator_never_sees_a_holdout_example(root: Path) -> None:
    config = _config(root)
    seen: list[str] = []
    real = default_factory(config)

    def recording(role: str, agent: AgentConfig, example: Example) -> Any:
        client = real(role, agent, example)
        if role != "curator":
            return client
        inner = client.with_structured_output

        def spy(schema: Any, **kw: Any) -> Any:
            runnable = inner(schema, **kw)

            def call(messages: Any) -> Any:
                seen.append(str(messages))
                return runnable.invoke(messages)

            return RunnableLambda(call)

        client.with_structured_output = spy
        return client

    result = asyncio.run(train(config, run_id="leak", factory=recording, clock=lambda: FIXED))
    dataset = json.loads((result.path / "dataset.json").read_text(encoding="utf-8"))
    held = [e["id"] for e in dataset["examples"] if e["split"] == "holdout"]
    assert len(seen) == 2 and held
    for prompt in seen:
        assert not [h for h in held if f'"{h}"' in prompt]


# --- promote --check --------------------------------------------------------------------


def test_promote_check_recomputes_from_the_ledger(root: Path) -> None:
    result = _train(root, run_id="pc")
    assert check_run(result.path)["status"] == "proposed"
    # Loosening the project's policy afterwards changes nothing: the run's own policy applies.
    manifest = root / "navigator-orchestrator.toml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "min_examples = 99\n", "utf-8")
    assert check_run(result.path)["status"] == "proposed"


def test_promote_check_refuses_tampered_or_eval_runs(root: Path) -> None:
    result = _train(root, run_id="tamper")
    metrics = json.loads((result.path / "metrics.json").read_text(encoding="utf-8"))
    metrics["candidate"]["rate"] = 1.0
    (result.path / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    with pytest.raises(PromotionError, match="modified after it was written"):
        check_run(result.path)
    evaluated = asyncio.run(evaluate(_config(root), run_id="ev", clock=lambda: FIXED))
    with pytest.raises(PromotionError, match="not train"):
        check_run(evaluated.path)
    with pytest.raises(PromotionError, match=r"no run\.json"):
        check_run(root)


def test_cli_train_and_promote(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ace", "train", "--project", str(root), "--run-id", "cli"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "proposed" and out["candidate_rate"] == 1.0
    run_dir = root / "ace" / "runs" / "cli"
    assert main(["ace", "promote", "--check", "--run", str(run_dir)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "proposed"
    (run_dir / "diff.md").write_text("edited", encoding="utf-8")
    assert main(["ace", "promote", "--check", "--run", str(run_dir)]) == 2
    assert "modified after it was written" in capsys.readouterr().err


def test_cli_promote_exits_1_unless_proposed(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = root / "navigator-orchestrator.toml"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "min_examples = 99\n", "utf-8")
    assert main(["ace", "train", "--project", str(root), "--run-id", "ro"]) == 0
    capsys.readouterr()
    run_dir = root / "ace" / "runs" / "ro"
    assert main(["ace", "promote", "--check", "--run", str(run_dir)]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "report-only"


def test_model_override_puts_every_agent_on_one_model(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = with_model(_config(root), "anthropic:some-model")
    assert {config.model_for(role) for role in config.agents} == {"anthropic:some-model"}
    built: list[str] = []

    class _Deps:
        llm = "real-client"

    def fake_build(model: str) -> _Deps:
        built.append(model)
        return _Deps()

    monkeypatch.setattr("navigator_orchestrator.ace.agents.build_deps", fake_build)
    client = default_factory(config)(
        "generator", config.agents["generator"], Example("x", {}, {}, {})
    )
    assert client == "real-client" and built == ["anthropic:some-model"]  # fakes skipped
    with pytest.raises(AceConfigError, match="provider"):
        with_model(_config(root), "no-colon")


def test_cli_model_flag(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ace", "eval", "--project", str(root), "--run-id", "m", "--model", "fake:x"]) == 0
    record = json.loads((root / "ace" / "runs" / "m" / "run.json").read_text(encoding="utf-8"))
    assert record["agents"]["generator"]["model"] == "fake:scripted (ace/fakes.json)"
    capsys.readouterr()
    assert main(["ace", "eval", "--project", str(root), "--model", "bad"]) == 2
