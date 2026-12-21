"""Dataset adapter for the ACE support-triage reference project.

The one piece of Python an ACE project needs. It reads the decisions log and
yields one `verkable.ace-example/1` per decided ticket:

- `inputs`: what the router saw (the ticket text). Never put the human's answer
  here: the generator sees `inputs`, and a label in it teaches nothing.
- `facts`: small typed attributes the playbook's scopes match on.
- `original`: the production router's answer; `human`: the lead's final answer.
- `sources`: files the example was built from, with the sha256 recorded when the
  human decided. A file edited since then is excluded from training.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any


def examples(root: Path) -> Iterator[dict[str, Any]]:
    log = root / "data" / "decisions.jsonl"
    for line in log.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        ticket = root / row["ticket"]
        yield {
            "id": row["id"],
            "inputs": {"ticket": ticket.read_text(encoding="utf-8").strip()},
            "facts": row["facts"],
            "original": {"team": row["original"]},
            "human": {"team": row["human"]},
            "sources": [{"path": row["ticket"], "sha256": row["sha256"]}],
        }
