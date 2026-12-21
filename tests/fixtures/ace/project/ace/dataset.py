"""Dataset adapter for the synthetic support-desk ACE project.

Reads the decisions log, and for each decided ticket yields one
`verkable.ace-example/1`: the ticket text as inputs, its facts, the production
router's queue and the human's queue, with the ticket file as a hashed source.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any


def examples(root: Path) -> Iterator[dict[str, Any]]:
    for line in (root / "data" / "decisions.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        ticket = root / row["ticket"]
        yield {
            "id": row["id"],
            "inputs": {
                "ticket": ticket.read_text(encoding="utf-8").strip() if ticket.is_file() else ""
            },
            "facts": row["facts"],
            "original": {"queue": row["original"]},
            "human": {"queue": row["human"]},
            "sources": [{"path": row["ticket"], "sha256": row["sha256"]}],
        }
