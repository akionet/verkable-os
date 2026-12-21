"""ACE-001 A2: config, dataset verification, split, agents, ledger and `ace eval`."""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from navigator_orchestrator.ace.agents import AgentError, Agents, ScriptedChatModel, default_factory
from navigator_orchestrator.ace.config import AceConfig, AceConfigError, AgentConfig, parse_ace
from navigator_orchestrator.ace.dataset import Example, collect, sha256_file
from navigator_orchestrator.ace.ledger import LedgerError, verify_run, write_run
from navigator_orchestrator.ace.playbook import Rule
from navigator_orchestrator.ace.runner import evaluate
from navigator_orchestrator.ace.split import split, stratum
from navigator_orchestrator.engine.prompts import PromptRegistry
from navigator_orchestrator.sdk.cli import main
from navigator_orchestrator.sdk.project import ProjectError, load_project

PROJECT = Path(__file__).parent / "fixtures" / "ace" / "project"
FIXED = datetime(2026, 12, 21, 9, 30, tzinfo=UTC)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    target = tmp_path / "project"
    shutil.copytree(PROJECT, target, ignore=shutil.ignore_patterns("runs"))
    return target


def _config(root: Path) -> AceConfig:
    project = load_project(root)
    return parse_ace(project.root, project.ace)


def _manifest(root: Path, text: str) -> None:
    (root / "navigator-orchestrator.toml").write_text(text, encoding="utf-8")


def _example(ident: str, *, original: str | None, human: str) -> Example:
    return Example(
        id=ident,
        inputs={"ticket": ident},
        facts={},
        human={"queue": human},
        original={"queue": original} if original is not None else None,
    )


# --- config -----------------------------------------------------------------


def test_the_fixture_project_parses(root: Path) -> None:
    config = _config(root)
    assert config.task == "ticket-routing" and config.answer_field == "queue"
    assert set(config.agents) == {"generator", "evaluator", "curator"}
    assert config.agents["generator"].output_schema is not None
    assert config.rel(config.playbook) == "ace/playbook.yaml"


def test_a_project_without_ace_is_an_error(root: Path) -> None:
    _manifest(root, "[paths]\nflows = 'flows'\n")
    with pytest.raises(AceConfigError, match=r"no \[ace\] table"):
        _config(root)


def test_ace_must_be_a_table(root: Path) -> None:
    _manifest(root, "ace = 'yes'\n")
    with pytest.raises(ProjectError, match=r"\[ace\] must be a table"):
        load_project(root)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("task = ''", "task is required"),
        ("answer_field = ''", "answer_field is required"),
        ("holdout = 1.0", "holdout must be a fraction"),
        ("seed = 'x'", "seed must be an integer"),
        ("model = 'claude'", "model must be"),
    ],
)
def test_bad_ace_settings(root: Path, line: str, message: str) -> None:
    text = (root / "navigator-orchestrator.toml").read_text(encoding="utf-8")
    key = line.split(" ", 1)[0]
    lines = [entry for entry in text.splitlines() if not entry.startswith(f"{key} ")]
    _manifest(root, "\n".join([*lines, line]) + "\n")
    with pytest.raises(AceConfigError, match=message):
        _config(root)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("role: generator\n", "prompt must be"),
        ("role: evaluator\nprompt: route-ticket@1\n", "role is 'evaluator'"),
        ("prompt: route-ticket@1\nextra: 1\n", "unknown keys"),
        ("prompt: route-ticket@1\n", "needs an output_schema"),
        (
            "prompt: route-ticket@1\noutput_schema: schemas/absent.json\n",
            "cannot read output_schema",
        ),
        (
            "prompt: route-ticket@1\ntemperature: hot\noutput_schema: schemas/route.json\n",
            "temperature",
        ),
        ("- a list\n", "is a mapping"),
    ],
)
def test_bad_agent_configs(root: Path, body: str, message: str) -> None:
    (root / "ace" / "agents" / "generator.yaml").write_text(body, encoding="utf-8")
    with pytest.raises(AceConfigError, match=message):
        _config(root)


def test_a_broken_adapter_is_reported(root: Path) -> None:
    (root / "ace" / "dataset.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
    with pytest.raises(AceConfigError, match="failed to import"):
        asyncio.run(evaluate(_config(root), run_id="x", clock=lambda: FIXED))


def test_an_adapter_without_examples_is_reported(root: Path) -> None:
    (root / "ace" / "dataset.py").write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(AceConfigError, match="must define examples"):
        asyncio.run(evaluate(_config(root), run_id="x", clock=lambda: FIXED))


# --- dataset ----------------------------------------------------------------


def test_examples_are_validated_and_verified(root: Path) -> None:
    ticket = root / "data" / "tickets" / "t01.txt"
    good = {"id": "a", "inputs": {}, "facts": {}, "human": {"queue": "sales"}}
    raw: list[Any] = [
        good,
        dict(good),  # duplicate id
        {"id": "b", "inputs": {}, "facts": {}},  # no human
        {"id": "c", "inputs": {}, "facts": {}, "human": {"other": 1}},
        {**good, "id": "d", "sources": [{"path": "data/absent.txt", "sha256": "0" * 64}]},
        {**good, "id": "e", "sources": [{"path": "data/tickets/t01.txt", "sha256": "0" * 64}]},
        {
            **good,
            "id": "f",
            "sources": [{"path": "data/tickets/t01.txt", "sha256": sha256_file(ticket)}],
        },
        "not a mapping",
    ]
    data = collect(raw, root, "queue")
    assert [e.id for e in data.examples] == ["a", "f"]
    reasons = {x.id: x.reason for x in data.excluded}
    assert reasons["a"] == "duplicate id"
    assert reasons["b"].startswith("contract: $")
    assert reasons["c"] == "human answer has no 'queue'"
    assert reasons["d"] == "missing source data/absent.txt"
    assert reasons["e"] == "sha256 mismatch for data/tickets/t01.txt"
    assert reasons["#7"] == "not a mapping"


def test_inputs_hash_ignores_key_order() -> None:
    a = Example("x", {"a": 1, "b": 2}, {}, {"queue": "q"})
    b = Example("x", {"b": 2, "a": 1}, {}, {"queue": "q"})
    assert a.inputs_sha256 == b.inputs_sha256


# --- split ------------------------------------------------------------------


def test_strata() -> None:
    assert stratum(_example("a", original="x", human="X "), "queue") == "agreed"
    assert stratum(_example("a", original="x", human="y"), "queue") == "disagreed"
    assert stratum(_example("a", original=None, human="y"), "queue") == "unknown"


def test_split_is_seeded_stratified_and_order_independent() -> None:
    examples = [_example(f"d{i}", original="x", human="y") for i in range(8)]
    examples += [_example(f"a{i}", original="x", human="x") for i in range(8)]
    one = split(examples, seed=3, holdout=0.25, answer_field="queue")
    two = split(list(reversed(examples)), seed=3, holdout=0.25, answer_field="queue")
    assert one == two
    held = [e.id for e in one.holdout]
    assert sum(i.startswith("d") for i in held) == 2 and sum(i.startswith("a") for i in held) == 2
    other = split(examples, seed=4, holdout=0.25, answer_field="queue")
    assert other.holdout != one.holdout


def test_a_single_example_stratum_stays_in_train() -> None:
    parts = split(
        [_example("only", original="x", human="y")], seed=1, holdout=0.5, answer_field="queue"
    )
    assert parts.holdout == () and len(parts.train) == 1


def test_zero_holdout_trains_on_everything() -> None:
    examples = [_example(f"e{i}", original="x", human="y") for i in range(4)]
    assert split(examples, seed=1, holdout=0.0, answer_field="queue").holdout == ()


# --- agents -----------------------------------------------------------------


def _agents(root: Path, answers: dict[str, Any]) -> Agents:
    config = _config(root)

    def factory(role: str, agent: AgentConfig, example: Example) -> ScriptedChatModel:
        return ScriptedChatModel(answers[role])

    return Agents(config, PromptRegistry.from_dir(config.prompts_dir), factory)


RULE = Rule(id="R-1", scope_id="global", kind="context", text="Read it all.", status="active")
CASE = _example("t", original="sales", human="billing")


def test_the_generator_answer_must_match_its_schema(root: Path) -> None:
    agents = _agents(root, {"generator": {"queue": "nowhere", "reason": "x"}})
    with pytest.raises(AgentError, match=r"generator: \$\.queue"):
        asyncio.run(agents.generate(CASE, [RULE]))


def test_a_model_failure_is_an_agent_error(root: Path) -> None:
    agents = _agents(root, {"generator": TimeoutError("slow")})
    with pytest.raises(AgentError, match="TimeoutError: slow"):
        asyncio.run(agents.generate(CASE, [RULE]))


def test_a_non_object_answer_is_an_agent_error(root: Path) -> None:
    agents = _agents(root, {"generator": ["billing"]})
    with pytest.raises(AgentError, match="expected a JSON object"):
        asyncio.run(agents.generate(CASE, [RULE]))


def test_the_evaluator_may_only_tag_rules_it_was_shown(root: Path) -> None:
    reflection = {
        "diagnosis": "x",
        "lessons": [],
        "rule_tags": [{"rule_id": "R-9", "tag": "harmful"}],
    }
    agents = _agents(root, {"evaluator": reflection})
    with pytest.raises(AgentError, match="not shown"):
        asyncio.run(agents.evaluate(CASE, [RULE], {"queue": "sales", "reason": "x"}))


def test_a_malformed_reflection_is_an_agent_error(root: Path) -> None:
    agents = _agents(
        root, {"evaluator": {"diagnosis": "x", "lessons": [{"text": "t"}], "rule_tags": []}}
    )
    with pytest.raises(AgentError, match=r"evaluator: \$\.lessons\[0\]"):
        asyncio.run(agents.evaluate(CASE, [RULE], {"queue": "sales", "reason": "x"}))


def test_prompts_receive_the_rules_and_inputs(root: Path) -> None:
    seen: list[str] = []

    class Recorder(ScriptedChatModel):
        def with_structured_output(self, schema: Any, **kwargs: Any) -> Any:
            runnable = super().with_structured_output(schema, **kwargs)

            def record(messages: Any) -> Any:
                seen.append(messages[0].content)
                return runnable.invoke(messages)

            from langchain_core.runnables import RunnableLambda  # noqa: PLC0415

            return RunnableLambda(record)

    config = _config(root)
    agents = Agents(
        config,
        PromptRegistry.from_dir(config.prompts_dir),
        lambda role, agent, example: Recorder({"queue": "billing", "reason": "r"}),
    )
    asyncio.run(agents.generate(CASE, [RULE]))
    assert "- [R-1] (context) Read it all." in seen[0]
    assert '"ticket": "t"' in seen[0]
    asyncio.run(agents.generate(CASE, []))
    assert "(none)" in seen[1]


# --- runner and ledger --------------------------------------------------------


def test_a_failed_example_is_recorded_and_the_run_continues(root: Path) -> None:
    fakes = json.loads((root / "ace" / "fakes.json").read_text(encoding="utf-8"))
    del fakes["generator"]["t05"]
    (root / "ace" / "fakes.json").write_text(json.dumps(fakes), encoding="utf-8")
    result = asyncio.run(evaluate(_config(root), run_id="gap", clock=lambda: FIXED))
    rows = [
        json.loads(x)
        for x in (result.path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    failed = [r for r in rows if "error" in r]
    assert [r["example_id"] for r in failed] == ["t05"]
    assert "no scripted generator answer for t05" in failed[0]["error"]
    assert len(rows) == 12


def test_metrics_compare_the_generator_with_production(root: Path) -> None:
    metrics = asyncio.run(evaluate(_config(root), run_id="m", clock=lambda: FIXED)).metrics
    holdout = metrics["holdout"]
    assert holdout["n"] == 4 and holdout["failed"] == 0
    assert holdout["original_n"] == 4
    assert 0 <= holdout["generator_rate"] <= 1 and 0 <= holdout["original_rate"] <= 1
    assert metrics["train"] == {"n": 8, "failed": 0, "reflections": 8}
    assert metrics["playbook_version"] == 3


def test_no_reflect_skips_the_evaluator(root: Path) -> None:
    metrics = asyncio.run(
        evaluate(_config(root), run_id="nr", reflect=False, clock=lambda: FIXED)
    ).metrics
    assert metrics["train"]["reflections"] == 0


def test_the_ledger_names_scripted_fakes(root: Path) -> None:
    result = asyncio.run(evaluate(_config(root), run_id="label", clock=lambda: FIXED))
    record = json.loads((result.path / "run.json").read_text(encoding="utf-8"))
    assert record["agents"]["generator"]["model"] == "fake:scripted (ace/fakes.json)"
    assert record["playbook"]["path"] == "ace/playbook.yaml"
    assert str(root) not in (result.path / "run.json").read_text(encoding="utf-8")


def test_the_default_run_id_is_time_and_fingerprint(root: Path) -> None:
    result = asyncio.run(evaluate(_config(root), clock=lambda: FIXED))
    stamp, fingerprint = result.run_id.split("-")
    assert stamp == "20261221T093000Z" and len(fingerprint) == 8


def test_the_default_run_id_changes_with_the_prompt(root: Path) -> None:
    first = asyncio.run(evaluate(_config(root), clock=lambda: FIXED)).run_id
    prompt = root / "ace" / "prompts" / "route-ticket" / "1.md"
    prompt.write_text(prompt.read_text(encoding="utf-8") + "Be brief.\n", encoding="utf-8")
    second = asyncio.run(evaluate(_config(root), clock=lambda: FIXED)).run_id
    assert first != second


def test_a_run_is_never_overwritten_and_tampering_shows(root: Path) -> None:
    config = _config(root)
    result = asyncio.run(evaluate(config, run_id="once", clock=lambda: FIXED))
    assert verify_run(result.path) == []
    with pytest.raises(LedgerError, match="never overwritten"):
        asyncio.run(evaluate(config, run_id="once", clock=lambda: FIXED))
    (result.path / "metrics.json").write_text("{}", encoding="utf-8")
    assert verify_run(result.path) == ["metrics.json"]


def test_a_manifest_outside_the_contract_is_refused(tmp_path: Path) -> None:
    with pytest.raises(LedgerError, match="ace-run/1"):
        write_run(tmp_path, "bad", {"schema": "nope"}, {"a.txt": "x"})
    assert not (tmp_path / "bad").exists()


def test_limit_uses_the_first_examples(root: Path) -> None:
    result = asyncio.run(evaluate(_config(root), run_id="lim", limit=4, clock=lambda: FIXED))
    record = json.loads((result.path / "run.json").read_text(encoding="utf-8"))
    assert record["dataset"]["examples"] == 4


def test_the_default_factory_uses_a_real_client_without_fakes(root: Path) -> None:
    text = (root / "navigator-orchestrator.toml").read_text(encoding="utf-8")
    _manifest(root, text.replace('fakes        = "ace/fakes.json"\n', ""))
    config = _config(root)
    client = default_factory(config)("generator", config.agents["generator"], CASE)
    assert type(client).__name__ == "FakeChatModel"


# --- CLI --------------------------------------------------------------------


def test_cli_eval(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ace", "eval", "--project", str(root), "--run-id", "cli", "--seed", "11"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["run_id"] == "cli" and out["metrics"]["holdout"]["n"] == 4
    record = json.loads((root / "ace" / "runs" / "cli" / "run.json").read_text(encoding="utf-8"))
    assert record["seed"] == 11
    assert main(["ace", "eval", "--project", str(root), "--run-id", "cli"]) == 2
    assert "never overwritten" in capsys.readouterr().err


def test_cli_eval_without_ace_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "navigator-orchestrator.toml").write_text("[paths]\n", encoding="utf-8")
    assert main(["ace", "eval", "--project", str(tmp_path)]) == 2
    assert "no [ace] table" in capsys.readouterr().err
