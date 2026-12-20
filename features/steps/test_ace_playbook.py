"""ACE-001 A1 acceptance over a synthetic playbook."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pytest_bdd import given, scenarios, then, when

from navigator_orchestrator.ace import Playbook, PlaybookError, parse_playbook, select

scenarios("ace-playbook.feature")

FIXTURE = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "ace" / "playbook.yaml"


@given("a synthetic support-desk playbook", target_fixture="case")
def playbook() -> dict[str, Any]:
    return {"raw": yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))}


@when("a rule in the playbook has an unknown kind")
def unknown_kind(case: dict[str, Any]) -> None:
    case["raw"]["rules"][3]["kind"] = "maybe"
    with pytest.raises(PlaybookError) as caught:
        case["playbook"] = parse_playbook(case["raw"])
    case["error"] = caught.value


@then("loading fails naming the JSON path of that rule's kind")
def failing_path(case: dict[str, Any]) -> None:
    assert case["error"].path == "$.rules[3].kind"


@then("no rules are selected from it")
def nothing_selected(case: dict[str, Any]) -> None:
    assert "playbook" not in case  # there is no playbook object to select from


@when("the case is a refund request on a paid billing plan")
def refund_case(case: dict[str, Any]) -> None:
    pb: Playbook = parse_playbook(case["raw"])
    case["playbook"] = pb
    case["selection"] = select(pb, {"area": "billing", "intent": "refund", "plan": "pro"})


@then("the selected scopes are billing-refunds, billing and global")
def scopes(case: dict[str, Any]) -> None:
    assert case["selection"].scopes == ("billing-refunds", "billing", "global")


@then("every selected rule belongs to one of those scopes")
def rules_in_scope(case: dict[str, Any]) -> None:
    chosen = case["selection"]
    assert chosen.rules and all(r.scope_id in chosen.scopes for r in chosen.rules)


@then("no outage rule is selected")
def no_outage(case: dict[str, Any]) -> None:
    assert all(r.scope_id != "outages" for r in case["selection"].rules)


@when("the case matches every scope in the playbook")
def every_scope(case: dict[str, Any]) -> None:
    pb = parse_playbook(case["raw"])
    case["playbook"] = pb
    case["selection"] = select(
        pb, {"area": "billing", "intent": "refund", "plan": "pro", "severity": "critical"}
    )
    case["dispute"] = select(pb, {"area": "billing", "intent": "dispute"})


@then("no retired or candidate rule is selected")
def only_active(case: dict[str, Any]) -> None:
    assert all(r.status == "active" for r in case["selection"].rules)
    assert {r.id for r in case["selection"].rules} == {"R-1", "R-2", "R-3", "R-4", "R-7"}


@then("no rule under a candidate scope is selected")
def candidate_scope(case: dict[str, Any]) -> None:
    assert "billing-disputes" not in case["dispute"].scopes
    assert all(r.scope_id != "billing-disputes" for r in case["dispute"].rules)
