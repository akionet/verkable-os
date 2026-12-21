"""Automated context engineering (ACE-001): offline-learnt, scoped playbooks.

A1 provides the playbook contract (`verkable.ace-playbook/1`) and the selection
of rules for a case. The training loop (generator, evaluator, curator) arrives
in later slices and builds on these types.
"""

from navigator_orchestrator.ace.playbook import (
    ROOT_SCOPE,
    SCHEMA_ID,
    Playbook,
    PlaybookError,
    Rule,
    Scope,
    load_playbook,
    parse_playbook,
)
from navigator_orchestrator.ace.selection import Selection, matched_scopes, matches, select

__all__ = [
    "ROOT_SCOPE",
    "SCHEMA_ID",
    "Playbook",
    "PlaybookError",
    "Rule",
    "Scope",
    "Selection",
    "load_playbook",
    "matched_scopes",
    "matches",
    "parse_playbook",
    "select",
]
