"""The offline ACE evaluation run (ACE-001 A2).

`evaluate` loads a project's dataset, verifies it, splits it, and:

- on the **holdout**, runs the generator with the current playbook and scores it
  against the human answer: the baseline every later candidate must beat;
- on **train**, runs the generator and then the evaluator, recording each
  reflection for the curator (A3). Holdout examples never reach the evaluator.

A failed call is that example's outcome, recorded with its error; the run
carries on (batches return outcomes, not results: DESIGN-RUN-001 §2.4).
Examples are processed one at a time in id order, so a run is reproducible.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from navigator_orchestrator.ace.agents import AgentError, Agents, ClientFactory, default_factory
from navigator_orchestrator.ace.config import AceConfig, load_adapter
from navigator_orchestrator.ace.dataset import Dataset, Example, canonical, collect, sha256_text
from navigator_orchestrator.ace.ledger import dump, jsonl, write_run
from navigator_orchestrator.ace.playbook import Playbook, load_playbook
from navigator_orchestrator.ace.selection import select
from navigator_orchestrator.ace.split import Split, agrees, split, stratum
from navigator_orchestrator.engine.prompts import PromptRegistry

Clock = Callable[[], datetime]


@dataclass(frozen=True, slots=True)
class RunResult:
    run_id: str
    path: Path
    metrics: Mapping[str, Any]


def harness_version() -> str:
    try:
        return f"navigator-orchestrator-api {version('navigator-orchestrator-api')}"
    except PackageNotFoundError:  # pragma: no cover - running from a bare checkout
        return "navigator-orchestrator-api (unknown)"


def _rate(agree: int, n: int) -> float | None:
    return round(agree / n, 4) if n else None


def _metrics(rows: list[dict[str, Any]], playbook: Playbook) -> dict[str, Any]:
    scored = [r for r in rows if r["split"] == "holdout"]
    ok = [r for r in scored if "error" not in r]
    gen = sum(1 for r in ok if r["agreed"])
    orig_rows = [r for r in scored if r["original_agreed"] is not None]
    orig = sum(1 for r in orig_rows if r["original_agreed"])
    per_scope: dict[str, dict[str, Any]] = {}
    for row in ok:
        for scope in row["scopes"]:
            entry = per_scope.setdefault(scope, {"n": 0, "agreed": 0})
            entry["n"] += 1
            entry["agreed"] += int(row["agreed"])
    for entry in per_scope.values():
        entry["rate"] = _rate(entry["agreed"], entry["n"])
    return {
        "playbook_version": playbook.version,
        "holdout": {
            "n": len(scored),
            "failed": len(scored) - len(ok),
            "generator_agreed": gen,
            "generator_rate": _rate(gen, len(ok)),
            "original_n": len(orig_rows),
            "original_agreed": orig,
            "original_rate": _rate(orig, len(orig_rows)),
        },
        "train": {
            "n": sum(1 for r in rows if r["split"] == "train"),
            "failed": sum(1 for r in rows if r["split"] == "train" and "error" in r),
            "reflections": sum(1 for r in rows if "reflection" in r),
        },
        "per_scope": dict(sorted(per_scope.items())),
    }


async def _row(
    agents: Agents,
    playbook: Playbook,
    example: Example,
    *,
    side: str,
    reflect: bool,
    field: str,
) -> dict[str, Any]:
    chosen = select(playbook, example.facts)
    original = example.original.get(field) if example.original else None
    row: dict[str, Any] = {
        "epoch": 0,
        "example_id": example.id,
        "split": side,
        "stratum": stratum(example, field),
        "inputs_sha256": example.inputs_sha256,
        "scopes": list(chosen.scopes),
        "rules": [r.id for r in chosen.rules],
        "human": example.human[field],
        "original_agreed": agrees(original, example.human[field]) if original is not None else None,
    }
    try:
        output = await agents.generate(example, chosen.rules)
        row["output"] = output
        row["agreed"] = agrees(output[field], example.human[field])
        if reflect and side == "train":
            row["reflection"] = await agents.evaluate(example, chosen.rules, output)
    except AgentError as exc:
        row["error"] = str(exc)
        row.setdefault("agreed", False)
    return row


def _model_label(config: AceConfig, role: str) -> str:
    """What actually answered: scripted fakes are named, never passed off as the model."""
    model = config.model_for(role)
    if model.startswith("fake:") and config.fakes is not None:
        return f"fake:scripted ({config.rel(config.fakes)})"
    return model


def _run_id(clock_now: datetime, fingerprint: str) -> str:
    return f"{clock_now.strftime('%Y%m%dT%H%M%SZ')}-{fingerprint[:8]}"


async def evaluate(
    config: AceConfig,
    *,
    run_id: str | None = None,
    seed: int | None = None,
    reflect: bool = True,
    limit: int | None = None,
    factory: ClientFactory | None = None,
    clock: Clock | None = None,
) -> RunResult:
    """Run the baseline evaluation and write one immutable run directory."""
    now = (clock or (lambda: datetime.now(UTC)))()
    playbook = load_playbook(config.playbook)
    dataset: Dataset = collect(load_adapter(config)(config.root), config.root, config.answer_field)
    examples = dataset.examples[:limit] if limit else dataset.examples
    use_seed = config.seed if seed is None else seed
    parts: Split = split(
        examples, seed=use_seed, holdout=config.holdout, answer_field=config.answer_field
    )

    prompts = PromptRegistry.from_dir(config.prompts_dir)
    prompts.validate_all(agent.prompt for agent in config.agents.values())
    agents = Agents(config, prompts, factory or default_factory(config))

    rows: list[dict[str, Any]] = []
    for example in sorted(examples, key=lambda e: e.id):
        side = parts.side(example.id)
        rows.append(
            await _row(
                agents, playbook, example, side=side, reflect=reflect, field=config.answer_field
            )
        )

    dataset_doc = {
        "examples": [
            {
                "id": e.id,
                "inputs_sha256": e.inputs_sha256,
                "split": parts.side(e.id),
                "stratum": stratum(e, config.answer_field),
            }
            for e in sorted(examples, key=lambda e: e.id)
        ],
        "excluded": [{"id": x.id, "reason": x.reason} for x in dataset.excluded],
    }
    metrics = _metrics(rows, playbook)
    playbook_text = config.playbook.read_text(encoding="utf-8-sig")
    files = {
        "dataset.json": dump(dataset_doc),
        "trace.jsonl": jsonl(rows),
        "metrics.json": dump(metrics),
        "playbook.yaml": playbook_text.replace("\r\n", "\n"),
    }
    for _role, agent in sorted(config.agents.items()):
        prompt = prompts.load(agent.prompt)
        files[f"prompts/{prompt.id}@{prompt.version}.md"] = prompt.template.replace("\r\n", "\n")

    agent_records = {
        role: {
            "model": _model_label(config, role),
            "temperature": agent.temperature,
            "prompt": agent.prompt,
            "prompt_sha256": agents.prompt_sha256(role),
            **(
                {"output_schema_sha256": sha256_text(canonical(agent.output_schema))}
                if agent.output_schema is not None
                else {}
            ),
        }
        for role, agent in sorted(config.agents.items())
    }
    fingerprint = hashlib.sha256(
        canonical(
            {
                "seed": use_seed,
                "dataset": dataset_doc,
                "playbook": sha256_text(playbook_text),
                "agents": agent_records,
                "reflect": reflect,
            }
        ).encode()
    ).hexdigest()
    rid = run_id or _run_id(now, fingerprint)
    manifest = {
        "schema": "verkable.ace-run/1",
        "run_id": rid,
        "mode": "eval",
        "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "harness": harness_version(),
        "project": {"workflow": playbook.workflow, "task": config.task},
        "playbook": {
            "path": config.rel(config.playbook),
            "version": playbook.version,
            "sha256": sha256_text(playbook_text),
        },
        "seed": use_seed,
        "holdout": config.holdout,
        "answer_field": config.answer_field,
        "agents": agent_records,
        "dataset": {
            "examples": len(examples),
            "excluded": len(dataset.excluded),
            "train": len(parts.train),
            "holdout": len(parts.holdout),
            "sha256": sha256_text(files["dataset.json"]),
        },
    }
    path = write_run(config.runs_dir, rid, manifest, files)
    return RunResult(rid, path, metrics)
