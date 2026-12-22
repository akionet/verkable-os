"""A pictured copy of the synthetic support-desk ACE project (ACE-001 A5).

Every ticket gets a screenshot. The scripted generator answers t02 with the
human's queue only when the screenshot reaches it, so a run can prove the
picture arrived.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures" / "ace" / "project"

ADAPTER = '''"""The support-desk adapter, plus one screenshot per ticket (ACE-001 A5 tests)."""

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
            "inputs": {"ticket": ticket.read_text(encoding="utf-8").strip()},
            "facts": row["facts"],
            "original": {"queue": row["original"]},
            "human": {"queue": row["human"]},
            "sources": [{"path": row["ticket"], "sha256": row["sha256"]}],
            "images": [{"path": row["image"], "sha256": row["image_sha256"]}],
        }
'''


def pictured_project(
    target: Path, *, images_on: tuple[str, ...] = ("generator", "evaluator")
) -> Path:
    shutil.copytree(FIXTURE, target, ignore=shutil.ignore_patterns("runs"))
    photos = target / "data" / "screens"
    photos.mkdir()
    rows = []
    log = target / "data" / "decisions.jsonl"
    for line in log.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        data = f"PNG screenshot of {row['id']}".encode()
        (photos / f"{row['id']}.png").write_bytes(data)
        row["image"] = f"data/screens/{row['id']}.png"
        row["image_sha256"] = hashlib.sha256(data).hexdigest()
        rows.append(json.dumps(row, sort_keys=True))
    log.write_text("\n".join(rows) + "\n", encoding="utf-8")
    (target / "ace" / "dataset.py").write_text(ADAPTER, encoding="utf-8")
    for role in images_on:
        agent = target / "ace" / "agents" / f"{role}.yaml"
        agent.write_text(agent.read_text(encoding="utf-8") + "images: true\n", encoding="utf-8")
    fakes_path = target / "ace" / "fakes.json"
    fakes = json.loads(fakes_path.read_text(encoding="utf-8"))
    blind = fakes["generator"]["t02"]
    fakes["generator"]["t02"] = {
        "$default": blind,
        "$variants": [
            {"images": True, "answer": {"queue": "billing", "reason": "scripted: the screenshot"}}
        ],
    }
    fakes_path.write_text(json.dumps(fakes, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return target
