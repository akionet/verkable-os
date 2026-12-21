"""Seeded, stratified train/holdout split (ACE-001 A2).

Examples are stratified by whether the production recommender agreed with the
human (`agreed`, `disagreed`, `unknown` when nothing was recorded), because the
disagreements are the signal and a holdout without any of them measures
nothing. Within each stratum the order is shuffled by a seeded RNG after
sorting by id, so the split depends only on the seed and the example ids, never
on the order the adapter happened to yield.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass

from navigator_orchestrator.ace.dataset import Example

STRATA = ("disagreed", "agreed", "unknown")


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
