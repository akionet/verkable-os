"""The immutable run directory, `verkable.ace-run/1` (ACE-001 A2).

A run is written to a temporary sibling directory and renamed into place only
when complete, so a run directory either exists whole or not at all, and an
existing one is never overwritten. `run.json` names the sha256 of every other
file, so an edit after the fact is detectable.

Everything is written with sorted keys and LF line endings: the same run on the
same inputs and seed is the same bytes.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterable, Mapping
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from navigator_orchestrator.ace.dataset import sha256_text

_SCHEMA = Path(__file__).parent / "schema" / "ace-run.v1.schema.json"


class LedgerError(RuntimeError):
    """The run directory could not be written, or already exists."""


@cache
def _validator() -> Draft202012Validator:
    return Draft202012Validator(json.loads(_SCHEMA.read_text(encoding="utf-8")))


def dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2) + "\n"


def jsonl(rows: Iterable[Any]) -> str:
    return "".join(
        json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
        for row in rows
    )


def write_run(
    runs_dir: Path, run_id: str, manifest: Mapping[str, Any], files: Mapping[str, str]
) -> Path:
    """Write `files` plus `run.json` (with their hashes) as one new directory."""
    final = runs_dir / run_id
    if final.exists():
        raise LedgerError(f"run {run_id} already exists at {final}; runs are never overwritten")
    record = dict(manifest)
    record["files"] = {name: sha256_text(text) for name, text in sorted(files.items())}
    errors = sorted(_validator().iter_errors(record), key=lambda e: e.json_path)
    if errors:
        raise LedgerError(
            f"run.json breaks verkable.ace-run/1 at {errors[0].json_path}: {errors[0].message}"
        )

    staging = runs_dir / f".{run_id}.partial"
    try:
        if staging.exists():
            shutil.rmtree(staging)
        for name, text in {**files, "run.json": dump(record)}.items():
            target = staging / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(text.encode("utf-8"))
        staging.rename(final)
    except OSError as exc:
        shutil.rmtree(staging, ignore_errors=True)
        raise LedgerError(f"cannot write run {run_id}: {exc}") from exc
    return final


def verify_run(run_dir: Path) -> list[str]:
    """Files whose bytes no longer match run.json; empty when intact."""
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    changed = []
    for name, digest in record["files"].items():
        path = run_dir / name
        if not path.is_file() or sha256_text(path.read_bytes().decode("utf-8")) != digest:
            changed.append(name)
    return changed
