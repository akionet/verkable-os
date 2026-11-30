"""Scrub guard: no tracked file may name the codebase this was extracted from.

`EXTRACTION.md` asks for a denylist grep before every publish and keeps the
pattern out of the repository, because committing the exact strings would
leave a searchable record of them. A grep nobody remembers to run did not stop
a later commit from reintroducing them, so this runs it on every `make check`.

The denylist is stored as salted SHA-256 digests of lowercase substrings, not
as text. That keeps the strings out of the tree; it is not secrecy — a short
common word is trivially recovered from its digest by anyone who tries. To add
a term, append `(len(term), sha256(SALT + term.lower()))`.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SALT = "scrub-v1:"

#: (length, salted sha256) of each denied lowercase substring.
DENIED: frozenset[tuple[int, str]] = frozenset(
    {
        (5, "2e2256ffef6029da23faf762b18d03718d9b06125ada5abf8e0f8fa0a74a2dc7"),
        (9, "f7ebc6c823dc08b7f9c1ec00903c369d8ec8eefa532402e647342b201bba8801"),
        (7, "7c7808cd304bcc19ef808ac72d71404ba2b0b7251ac2171c287e13565dbf62fd"),
        (9, "ff7b5c81bff53085064f395b8426e9a5e9da6cde62ac235b834bc7c60b06e4b7"),
        (6, "e1875a5146910239a6db272ab099f90387f5081218693b51bae6ee57c84421f5"),
    }
)
LENGTHS = sorted({length for length, _ in DENIED})
DIGESTS = {digest for _, digest in DENIED}
TOKEN = re.compile(r"[a-z0-9]+")


def _tracked_files() -> list[Path]:
    try:
        listed = subprocess.run(
            ["git", "ls-files", "-z"],  # noqa: S607 - git on PATH is the point
            cwd=ROOT,
            check=True,
            capture_output=True,
        ).stdout.decode()
        return [ROOT / name for name in listed.split("\0") if name]
    except (OSError, subprocess.CalledProcessError):  # pragma: no cover - no git
        skip = {".git", ".venv", "node_modules", ".mypy_cache", ".ruff_cache", ".pytest_cache"}
        return [p for p in ROOT.rglob("*") if p.is_file() and not skip & set(p.parts)]


def _hits(text: str) -> set[str]:
    found: set[str] = set()
    for token in TOKEN.findall(text.lower()):
        for size in LENGTHS:
            for start in range(len(token) - size + 1):
                piece = token[start : start + size]
                if hashlib.sha256((SALT + piece).encode()).hexdigest() in DIGESTS:
                    found.add(piece)
    return found


def test_denylist_matches_itself() -> None:
    """Guard the guard: a digest typo would make the scan silently pass."""
    assert len(DENIED) == len(DIGESTS)
    assert not _hits("an ordinary sentence about client onboarding")


def test_no_tracked_file_names_the_origin() -> None:
    offenders: dict[str, set[str]] = {}
    for path in _tracked_files():
        if not path.is_file():
            continue
        relative = path.relative_to(ROOT).as_posix()
        found = _hits(relative)
        try:
            found |= _hits(path.read_text(encoding="utf-8"))
        except UnicodeDecodeError:
            continue
        if found:
            # Report the file, not the matched word: the failure message
            # should not print the term either.
            offenders[relative] = {f"<{len(word)} chars>" for word in found}
    assert not offenders, f"denylisted terms in: {sorted(offenders)}"
