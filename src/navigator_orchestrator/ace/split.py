"""Seeded, stratified train/holdout split (ACE-001 A2).

Examples are stratified by whether the production recommender agreed with the
human (`agreed`, `disagreed`, `unknown` when nothing was recorded), because the
disagreements are the signal and a holdout without any of them measures
nothing. Within each stratum the order is shuffled by a seeded RNG after
sorting by id, so the split depends only on the seed and the example ids, never
on the order the adapter happened to yield.

A **fixed test set** (ACE-001 A6) replaces the random holdout with examples a
human chose in advance: the holdout is exactly those ids and every other
example is train, so a test set can't leak into training and two runs, or two
playbooks, are compared on the same examples. A listed id that is missing or
excluded is an error, never a silent shrink: a smaller test set is a different
test.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from navigator_orchestrator.ace.dataset import Dataset, Example

STRATA = ("disagreed", "agreed", "unknown")
SHOW_PROBLEMS = 10  # test-set ids named in an error before "and N more"


@dataclass(frozen=True, slots=True)
class Split:
    train: tuple[Example, ...]
    holdout: tuple[Example, ...]

    def side(self, example_id: str) -> str:
        return "holdout" if any(e.id == example_id for e in self.holdout) else "train"


def norm(value: object) -> object:
    return value.casefold().strip() if isinstance(value, str) else value


def agrees(answer: object, human: object) -> bool:
    return answer is not None and norm(answer) == norm(human)


def stratum(example: Example, answer_field: str) -> str:
    if example.original is None or answer_field not in example.original:
        return "unknown"
    same = agrees(example.original[answer_field], example.human[answer_field])
    return "agreed" if same else "disagreed"


def split(examples: Sequence[Example], *, seed: int, holdout: float, answer_field: str) -> Split:
    train: list[Example] = []
    held: list[Example] = []
    for name in STRATA:
        group = sorted(
            (e for e in examples if stratum(e, answer_field) == name), key=lambda e: e.id
        )
        # Not security: a reproducible shuffle is the point.
        random.Random(f"{seed}:{name}").shuffle(group)  # noqa: S311
        take = math.floor(len(group) * holdout + 0.5) if len(group) > 1 else 0
        held.extend(group[:take])
        train.extend(group[take:])
    return Split(
        train=tuple(sorted(train, key=lambda e: e.id)),
        holdout=tuple(sorted(held, key=lambda e: e.id)),
    )


class TestSetError(ValueError):
    """A fixed test set that doesn't match the dataset."""

    __test__ = False  # not a pytest class, despite the name


def read_test_set(path: Path) -> tuple[str, ...]:
    """Example ids, one per line (`#` starts a comment), or a JSON list of strings."""
    import json  # noqa: PLC0415

    text = path.read_text(encoding="utf-8-sig")
    if text.lstrip().startswith("["):
        ids = json.loads(text)
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise TestSetError(f"{path.name}: a JSON test set must be a list of ids")
    else:
        ids = [line.split("#", 1)[0].strip() for line in text.splitlines()]
    return tuple(i for i in ids if i)


def fixed_split(dataset: Dataset, examples: Sequence[Example], test_ids: Sequence[str]) -> Split:
    """The holdout is exactly `test_ids`; everything else is train."""
    if not test_ids:
        raise TestSetError("the test set is empty")
    counts: dict[str, int] = {}
    for i in test_ids:
        counts[i] = counts.get(i, 0) + 1
    dupes = sorted(i for i, n in counts.items() if n > 1)
    if dupes:
        raise TestSetError(f"the test set lists {', '.join(dupes)} more than once")
    present = {e.id for e in examples}
    excluded = {x.id: x.reason for x in dataset.excluded}
    problems = [
        f"{i} (excluded: {excluded[i]})" if i in excluded else f"{i} (not in the dataset)"
        for i in test_ids
        if i not in present
    ]
    if problems:
        more = len(problems) - SHOW_PROBLEMS
        shown = "; ".join(problems[:SHOW_PROBLEMS]) + (f"; and {more} more" if more > 0 else "")
        raise TestSetError(
            f"{len(problems)} of {len(test_ids)} test-set example(s) can't be scored: {shown}. "
            "Fix the data or the list; a test set never shrinks silently."
        )
    wanted = set(test_ids)
    return Split(
        train=tuple(sorted((e for e in examples if e.id not in wanted), key=lambda e: e.id)),
        holdout=tuple(sorted((e for e in examples if e.id in wanted), key=lambda e: e.id)),
    )
