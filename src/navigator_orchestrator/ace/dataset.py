"""Examples: validate the adapter's output and verify their sources (ACE-001 A2).

An example that fails its contract, repeats an id, or whose source files do not
hash to the recorded values is **excluded and listed**, never trained on. That
is the whole defence against learning from a record that changed after the
human decided it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

_SCHEMA = Path(__file__).parent / "schema" / "ace-example.v1.schema.json"


@dataclass(frozen=True, slots=True)
class Example:
    id: str
    inputs: Mapping[str, Any]
    facts: Mapping[str, Any]
    human: Mapping[str, Any]
    original: Mapping[str, Any] | None = None
    meta: Mapping[str, Any] = field(default_factory=dict)

    @property
    def inputs_sha256(self) -> str:
        return sha256_text(canonical(self.inputs))


@dataclass(frozen=True, slots=True)
class Excluded:
    id: str
    reason: str


@dataclass(frozen=True, slots=True)
class Dataset:
    examples: tuple[Example, ...]
    excluded: tuple[Excluded, ...]


def canonical(value: Any) -> str:
    """The one JSON spelling used for hashing and for the ledger."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 16), b""):
            digest.update(block)
    return digest.hexdigest()


@cache
def _validator() -> Draft202012Validator:
    return Draft202012Validator(json.loads(_SCHEMA.read_text(encoding="utf-8")))


def collect(raw: Iterable[Mapping[str, Any]], root: Path, answer_field: str) -> Dataset:
    """Validate and verify every example the adapter yields; keep adapter order."""
    kept: list[Example] = []
    excluded: list[Excluded] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        ident = str(item.get("id", f"#{index}")) if isinstance(item, Mapping) else f"#{index}"
        reason = _problem(item, root, answer_field, seen)
        if reason is not None:
            excluded.append(Excluded(ident, reason))
            continue
        seen.add(ident)
        kept.append(
            Example(
                id=ident,
                inputs=item["inputs"],
                facts=item["facts"],
                human=item["human"],
                original=item.get("original"),
                meta=item.get("meta", {}),
            )
        )
    return Dataset(tuple(kept), tuple(excluded))


def _problem(item: Any, root: Path, answer_field: str, seen: set[str]) -> str | None:
    if not isinstance(item, Mapping):
        return "not a mapping"
    errors = sorted(_validator().iter_errors(item), key=lambda e: e.json_path)
    if errors:
        return f"contract: {errors[0].json_path}: {errors[0].message}"
    if item["id"] in seen:
        return "duplicate id"
    if answer_field not in item["human"]:
        return f"human answer has no {answer_field!r}"
    return _source_problem(item.get("sources", ()), root)


def _source_problem(sources: Iterable[Mapping[str, str]], root: Path) -> str | None:
    for source in sources:
        path = Path(source["path"])
        target = path if path.is_absolute() else root / path
        if not target.is_file():
            return f"missing source {source['path']}"
        if sha256_file(target) != source["sha256"]:
            return f"sha256 mismatch for {source['path']}"
    return None
