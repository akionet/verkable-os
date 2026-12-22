"""The offline ACE runs: evaluation (ACE-001 A2) and training (A3).

`evaluate` loads a project's dataset, verifies it, splits it, and:

- on the **holdout**, runs the generator with the current playbook and scores it
  against the human answer: the baseline every later candidate must beat;
- on **train**, runs the generator and then the evaluator, recording each
  reflection for the curator (A3). Holdout examples never reach the evaluator.

`train` adds the curator: after each mini-batch of training examples, the
evaluator's rule tags and the curator's proposed operations are applied to the
playbook (see `curator.py`), and the next batch is generated with the result.
At the end the holdout is scored again with the candidate, the promotion check
decides `proposed`, `rejected` or `report-only`, and the run directory holds the
candidate playbook and `diff.md` for a human to review. Nothing writes the
project's playbook.

A failed call is that example's outcome, recorded with its error; the run
carries on (batches return outcomes, not results: DESIGN-RUN-001 §2.4).
Examples are processed one at a time in id order, so a run is reproducible.
"""

from __future__ import annotations

import copy
import hashlib
import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import yaml

from navigator_orchestrator.ace.agents import AgentError, Agents, ClientFactory, default_factory
from navigator_orchestrator.ace.config import AceConfig, AceConfigError, load_adapter
from navigator_orchestrator.ace.curator import Curation, curator_inputs, tags_from
from navigator_orchestrator.ace.dataset import Dataset, Example, canonical, collect, sha256_text
from navigator_orchestrator.ace.ledger import dump, jsonl, write_run
from navigator_orchestrator.ace.playbook import Playbook, load_playbook, parse_playbook
from navigator_orchestrator.ace.promote import check, compare_scopes, holdout_scores, render_diff
from navigator_orchestrator.ace.selection import select
from navigator_orchestrator.ace.split import (
    Split,
    TestSetError,
    agrees,
    fixed_split,
    split,
    stratum,
)
from navigator_orchestrator.engine.prompts import PromptRegistry

Clock = Callable[[], datetime]


@dataclass(frozen=True, slots=True)
class RunResult:
    run_id: str
    path: Path
    metrics: Mapping[str, Any]


EVAL_ROLES = ("generator", "evaluator")
TRAIN_ROLES = ("generator", "evaluator", "curator")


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
    phase: str,
    epoch: int = 0,
) -> dict[str, Any]:
    chosen = select(playbook, example.facts)
    original = example.original.get(field) if example.original else None
    row: dict[str, Any] = {
        "epoch": epoch,
        "phase": phase,
        "example_id": example.id,
        "split": side,
        "stratum": stratum(example, field),
        "inputs_sha256": example.inputs_sha256,
        **({"images_sha256": example.images_sha256} if example.images else {}),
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


@dataclass(slots=True)
class _Prepared:
    playbook: Playbook
    playbook_text: str
    dataset: Dataset
    examples: Sequence[Example]
    parts: Split
    prompts: PromptRegistry
    agents: Agents
    seed: int
    test_set: tuple[str, ...] | None = None


def _prepare(
    config: AceConfig,
    *,
    seed: int | None,
    limit: int | None,
    factory: ClientFactory | None,
    roles: Sequence[str],
    test_set: Sequence[str] | None = None,
) -> _Prepared:
    playbook = load_playbook(config.playbook)
    dataset: Dataset = collect(load_adapter(config)(config.root), config.root, config.answer_field)
    examples = dataset.examples[:limit] if limit else dataset.examples
    _require_image_agents(config, examples, roles)
    use_seed = config.seed if seed is None else seed
    if test_set is not None:
        if limit:
            raise AceConfigError("--limit can't be combined with a test set: it would cut it")
        try:
            parts = fixed_split(dataset, examples, test_set)
        except TestSetError as exc:
            raise AceConfigError(str(exc)) from exc
    else:
        parts = split(
            examples, seed=use_seed, holdout=config.holdout, answer_field=config.answer_field
        )
    prompts = PromptRegistry.from_dir(config.prompts_dir)
    prompts.validate_all(agent.prompt for role, agent in config.agents.items() if role in roles)
    return _Prepared(
        playbook=playbook,
        playbook_text=config.playbook.read_text(encoding="utf-8-sig"),
        dataset=dataset,
        examples=sorted(examples, key=lambda e: e.id),
        parts=parts,
        prompts=prompts,
        agents=Agents(config, prompts, factory or default_factory(config)),
        seed=use_seed,
        test_set=tuple(sorted(test_set)) if test_set is not None else None,
    )


def _require_image_agents(
    config: AceConfig, examples: Sequence[Example], roles: Sequence[str]
) -> None:
    """Refuse, before any call, to judge pictured examples with a model that won't see them."""
    pictured = sum(1 for e in examples if e.images)
    if not pictured:
        return
    blind = [r for r in ("generator", "evaluator") if r in roles and not config.agents[r].images]
    if blind:
        raise AceConfigError(
            f"{pictured} example(s) carry images, but the {' and '.join(blind)} agent(s) do not "
            "say `images: true`. Set it on each, for a model that accepts images; a model is "
            "never judged without the picture the human saw."
        )


def _dataset_doc(prep: _Prepared, field: str) -> dict[str, Any]:
    return {
        "examples": [
            {
                "id": e.id,
                "inputs_sha256": e.inputs_sha256,
                **({"images_sha256": e.images_sha256} if e.images else {}),
                "split": prep.parts.side(e.id),
                "stratum": stratum(e, field),
            }
            for e in prep.examples
        ],
        "excluded": [{"id": x.id, "reason": x.reason} for x in prep.dataset.excluded],
    }


def _agent_records(
    config: AceConfig, prep: _Prepared, roles: Sequence[str]
) -> dict[str, dict[str, Any]]:
    return {
        role: {
            "model": _model_label(config, role),
            "temperature": agent.temperature,
            "prompt": agent.prompt,
            "prompt_sha256": prep.agents.prompt_sha256(role),
            **(
                {"output_schema_sha256": sha256_text(canonical(agent.output_schema))}
                if agent.output_schema is not None
                else {}
            ),
        }
        for role, agent in sorted(config.agents.items())
        if role in roles
    }


def _prompt_files(config: AceConfig, prep: _Prepared, roles: Sequence[str]) -> dict[str, str]:
    files = {}
    for role, agent in sorted(config.agents.items()):
        if role in roles:
            prompt = prep.prompts.load(agent.prompt)
            files[f"prompts/{prompt.id}@{prompt.version}.md"] = prompt.template.replace(
                "\r\n", "\n"
            )
    return files


def _fingerprint(parts: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical(parts).encode()).hexdigest()


def _manifest(
    config: AceConfig,
    prep: _Prepared,
    *,
    rid: str,
    mode: str,
    now: datetime,
    agents: Mapping[str, Any],
    dataset_sha256: str,
) -> dict[str, Any]:
    return {
        "schema": "verkable.ace-run/1",
        "run_id": rid,
        "mode": mode,
        "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "harness": harness_version(),
        "project": {"workflow": prep.playbook.workflow, "task": config.task},
        "playbook": {
            "path": config.rel(config.playbook),
            "version": prep.playbook.version,
            "sha256": sha256_text(prep.playbook_text),
        },
        "seed": prep.seed,
        "holdout": config.holdout,
        **({"test_set": _test_set_record(prep)} if prep.test_set is not None else {}),
        "answer_field": config.answer_field,
        "agents": agents,
        "dataset": {
            "examples": len(prep.examples),
            "excluded": len(prep.dataset.excluded),
            "train": len(prep.parts.train),
            "holdout": len(prep.parts.holdout),
            "sha256": dataset_sha256,
        },
    }


def _test_set_record(prep: _Prepared) -> dict[str, Any]:
    ids = prep.test_set or ()
    return {"n": len(ids), "sha256": sha256_text("\n".join(ids) + "\n")}


def _answers(rows: Sequence[Mapping[str, Any]], field: str) -> dict[str, dict[str, int]]:
    """On the test set: how often each human answer met each generator answer."""
    table: dict[str, dict[str, int]] = {}
    for row in rows:
        if row["split"] != "holdout":
            continue
        human = str(row["human"])
        got = "error" if "error" in row else str((row.get("output") or {}).get(field))
        cell = table.setdefault(human, {})
        cell[got] = cell.get(got, 0) + 1
    return {h: dict(sorted(c.items())) for h, c in sorted(table.items())}


async def evaluate(
    config: AceConfig,
    *,
    run_id: str | None = None,
    seed: int | None = None,
    reflect: bool = True,
    limit: int | None = None,
    test_set: Sequence[str] | None = None,
    factory: ClientFactory | None = None,
    clock: Clock | None = None,
) -> RunResult:
    """Run the baseline evaluation and write one immutable run directory.

    With `test_set`, only those examples are run and scored (ACE-001 A6): the
    measurement for comparing playbooks. Train examples are listed in
    dataset.json but not run, and metrics gain `test.answers`.
    """
    now = (clock or (lambda: datetime.now(UTC)))()
    prep = _prepare(
        config, seed=seed, limit=limit, factory=factory, roles=EVAL_ROLES, test_set=test_set
    )
    rows: list[dict[str, Any]] = []
    for example in prep.examples:
        side = prep.parts.side(example.id)
        if prep.test_set is not None and side == "train":
            continue
        rows.append(
            await _row(
                prep.agents,
                prep.playbook,
                example,
                side=side,
                reflect=reflect,
                field=config.answer_field,
                phase="baseline" if side == "holdout" else "train",
            )
        )

    dataset_doc = _dataset_doc(prep, config.answer_field)
    metrics = _metrics(rows, prep.playbook)
    if prep.test_set is not None:
        metrics["test"] = {**_test_set_record(prep), "answers": _answers(rows, config.answer_field)}
    files = {
        "dataset.json": dump(dataset_doc),
        "trace.jsonl": jsonl(rows),
        "metrics.json": dump(metrics),
        "playbook.yaml": prep.playbook_text.replace("\r\n", "\n"),
        **_prompt_files(config, prep, EVAL_ROLES),
    }
    agent_records = _agent_records(config, prep, EVAL_ROLES)
    fingerprint = _fingerprint(
        {
            "seed": prep.seed,
            "dataset": dataset_doc,
            "playbook": sha256_text(prep.playbook_text),
            "agents": agent_records,
            "reflect": reflect,
            **({"test_set": prep.test_set} if prep.test_set is not None else {}),
        }
    )
    rid = run_id or _run_id(now, fingerprint)
    manifest = _manifest(
        config,
        prep,
        rid=rid,
        mode="eval",
        now=now,
        agents=agent_records,
        dataset_sha256=sha256_text(files["dataset.json"]),
    )
    path = write_run(config.runs_dir, rid, manifest, files)
    return RunResult(rid, path, metrics)


@dataclass(frozen=True, slots=True)
class TrainResult:
    run_id: str
    path: Path
    metrics: Mapping[str, Any]

    @property
    def status(self) -> str:
        status: str = self.metrics["promotion"]["status"]
        return status


def _batches(ids: list[str], size: int) -> list[list[str]]:
    return [ids[i : i + size] for i in range(0, len(ids), size)]


def candidate_yaml(raw: Mapping[str, Any], run_id: str) -> str:
    header = (
        f"# Candidate playbook from ACE run {run_id}. Review diff.md in the same run.\n"
        "# It is not live until a human merges it.\n"
    )
    return header + yaml.safe_dump(dict(raw), sort_keys=False, allow_unicode=True, width=100)


async def _train_batch(
    prep: _Prepared,
    config: AceConfig,
    raw: dict[str, Any],
    batch: Sequence[str],
    *,
    epoch: int,
    key: str,
    version: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Generate and reflect on one mini-batch, then curate: (rows, outcomes, new raw)."""
    field = config.answer_field
    by_id = {e.id: e for e in prep.examples}
    current = parse_playbook(raw)
    batch_rows = []
    for example_id in batch:
        row = await _row(
            prep.agents, current, by_id[example_id],
            side="train", reflect=True, field=field, phase="train", epoch=epoch,
        )  # fmt: skip
        row["batch"] = key
        batch_rows.append(row)

    reflected = [r for r in batch_rows if "reflection" in r]
    curation = Curation(raw, version=version, allowed_evidence=frozenset(batch), dedup=config.dedup)
    curation.apply_all(
        tags_from([(r["example_id"], r["reflection"]) for r in reflected]), source="harness"
    )
    curate_row: dict[str, Any] = {
        "epoch": epoch,
        "phase": "curate",
        "batch": key,
        "examples": sorted(batch),
    }
    if reflected:
        facts = {r["example_id"]: by_id[r["example_id"]].facts for r in reflected}
        try:
            answer = await prep.agents.curate(
                key, curator_inputs(curation.raw, reflected, facts, field)
            )
            curation.apply_all(answer["operations"])
        except AgentError as exc:
            curate_row["error"] = str(exc)
    curate_row["operations"] = [o.as_dict() for o in curation.outcomes]
    outcomes = [{"batch": key, **o.as_dict()} for o in curation.outcomes]
    return [*batch_rows, curate_row], outcomes, curation.raw


async def train(
    config: AceConfig,
    *,
    run_id: str | None = None,
    seed: int | None = None,
    epochs: int | None = None,
    batch_size: int | None = None,
    limit: int | None = None,
    test_set: Sequence[str] | None = None,
    factory: ClientFactory | None = None,
    clock: Clock | None = None,
) -> TrainResult:
    """Train a candidate playbook offline and write one immutable run directory.

    With `test_set`, the holdout is exactly those examples (ACE-001 A6), so they
    are never trained on and the promotion check is scored on them.
    """
    if "curator" not in config.agents:
        raise AceConfigError(
            f"ace train needs a curator agent: add {config.rel(config.agents_dir)}/curator.yaml"
        )
    for name, value in (("epochs", epochs), ("batch_size", batch_size)):
        if value is not None and value < 1:
            raise AceConfigError(f"{name} must be at least 1, got {value}")
    now = (clock or (lambda: datetime.now(UTC)))()
    prep = _prepare(
        config, seed=seed, limit=limit, factory=factory, roles=TRAIN_ROLES, test_set=test_set
    )
    field = config.answer_field
    use_epochs = config.epochs if epochs is None else epochs
    use_batch = config.batch_size if batch_size is None else batch_size

    dataset_doc = _dataset_doc(prep, field)
    agent_records = _agent_records(config, prep, TRAIN_ROLES)
    settings = {"epochs": use_epochs, "batch_size": use_batch, "dedup": config.dedup}
    fingerprint = _fingerprint(
        {
            "mode": "train",
            "seed": prep.seed,
            "dataset": dataset_doc,
            "playbook": sha256_text(prep.playbook_text),
            "agents": agent_records,
            "train": settings,
            "policy": config.policy(),
        }
    )
    rid = run_id or _run_id(now, fingerprint)
    version = prep.playbook.version + 1

    rows: list[dict[str, Any]] = []
    for example in prep.parts.holdout:
        rows.append(
            await _row(
                prep.agents, prep.playbook, example,
                side="holdout", reflect=False, field=field, phase="baseline",
            )
        )  # fmt: skip

    base_raw = copy.deepcopy(dict(prep.playbook.raw))
    raw: dict[str, Any] = copy.deepcopy(base_raw)
    outcomes: list[dict[str, Any]] = []
    batches = 0
    for epoch in range(1, use_epochs + 1):
        order = sorted(e.id for e in prep.parts.train)
        # Not security: a reproducible order is the point.
        random.Random(f"{prep.seed}:epoch:{epoch}").shuffle(order)  # noqa: S311
        for index, batch in enumerate(_batches(order, use_batch), 1):
            batches += 1
            batch_rows, batch_outcomes, raw = await _train_batch(
                prep, config, raw, batch, epoch=epoch, key=f"e{epoch}-b{index}", version=version
            )
            rows.extend(batch_rows)
            outcomes.extend(batch_outcomes)

    raw["version"] = version
    raw["promoted_from_run"] = rid
    candidate = parse_playbook(raw)
    for example in prep.parts.holdout:
        rows.append(
            await _row(
                prep.agents, candidate, example,
                side="holdout", reflect=False, field=field, phase="candidate",
            )
        )  # fmt: skip

    metrics = _train_metrics(rows, prep, outcomes, field=field, epochs=use_epochs, batches=batches)
    metrics["changes"] = _changed(base_raw, raw)
    metrics["promotion"] = check(metrics, config.policy())
    candidate_text = candidate_yaml(raw, rid)
    files = {
        "dataset.json": dump(dataset_doc),
        "trace.jsonl": jsonl(rows),
        "metrics.json": dump(metrics),
        "playbook.yaml": prep.playbook_text.replace("\r\n", "\n"),
        "playbook.candidate.yaml": candidate_text,
        "diff.md": render_diff(base_raw, raw, outcomes, metrics, rid),
        **_prompt_files(config, prep, TRAIN_ROLES),
    }
    manifest = _manifest(
        config,
        prep,
        rid=rid,
        mode="train",
        now=now,
        agents=agent_records,
        dataset_sha256=sha256_text(files["dataset.json"]),
    )
    manifest.update(
        {
            "train": settings,
            "policy": config.policy(),
            "candidate": {"version": version, "sha256": sha256_text(candidate_text)},
            "promotion": metrics["promotion"]["status"],
        }
    )
    path = write_run(config.runs_dir, rid, manifest, files)
    return TrainResult(rid, path, metrics)


def _changed(base: Mapping[str, Any], raw: Mapping[str, Any]) -> bool:
    return bool(base["scopes"] != raw["scopes"] or base["rules"] != raw["rules"])


def _train_metrics(
    rows: Sequence[Mapping[str, Any]],
    prep: _Prepared,
    outcomes: Sequence[Mapping[str, Any]],
    *,
    field: str,
    epochs: int,
    batches: int,
) -> dict[str, Any]:
    baseline = holdout_scores([r for r in rows if r["phase"] == "baseline"])
    candidate = holdout_scores([r for r in rows if r["phase"] == "candidate"])
    original = [r for r in rows if r["phase"] == "baseline" and r["original_agreed"] is not None]
    original_agreed = sum(1 for r in original if r["original_agreed"])
    trained = [r for r in rows if r["phase"] == "train"]
    counts = {name: 0 for name in ("applied", "dedup", "dropped")}
    for outcome in outcomes:
        counts[outcome["outcome"]] += 1
    return {
        "mode": "train",
        "base_version": prep.playbook.version,
        "candidate_version": prep.playbook.version + 1,
        "data": {
            "examples": len(prep.examples),
            "disagreed": sum(1 for e in prep.examples if stratum(e, field) == "disagreed"),
            "train": len(prep.parts.train),
            "holdout": len(prep.parts.holdout),
        },
        "baseline": baseline,
        "candidate": candidate,
        "original": {
            "n": len(original),
            "agreed": original_agreed,
            "rate": _rate(original_agreed, len(original)),
        },
        "per_scope": compare_scopes(baseline, candidate),
        "train": {
            "epochs": epochs,
            "batches": batches,
            "rows": len(trained),
            "failed": sum(1 for r in trained if "error" in r),
            "reflections": sum(1 for r in trained if "reflection" in r),
            "curator_failures": sum(1 for r in rows if r["phase"] == "curate" and "error" in r),
            "operations": counts,
        },
    }
