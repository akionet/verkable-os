"""ACE-001 A1: the playbook contract, the scope matcher and rule selection."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from navigator_orchestrator.ace import (
    PlaybookError,
    load_playbook,
    matched_scopes,
    matches,
    parse_playbook,
    select,
)
from navigator_orchestrator.sdk.cli import main

FIXTURE = Path(__file__).parent / "fixtures" / "ace" / "playbook.yaml"


@pytest.fixture
def raw() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(FIXTURE.read_text(encoding="utf-8"))
    return data


def _ids(facts: dict[str, Any], **budget: int) -> list[str]:
    return [r.id for r in select(load_playbook(FIXTURE), facts, **budget).rules]


# --- contract ---------------------------------------------------------------


def test_the_fixture_is_valid() -> None:
    playbook = load_playbook(FIXTURE)
    assert (playbook.workflow, playbook.task, playbook.version) == (
        "support-desk",
        "ticket-routing",
        3,
    )
    assert len(playbook.scopes) == 5 and len(playbook.rules) == 8


@pytest.mark.parametrize(
    ("mutate", "path"),
    [
        (lambda d: d.update(schema="verkable.ace-playbook/2"), "$.schema"),
        (lambda d: d["rules"][2].update(kind="maybe"), "$.rules[2].kind"),
        (lambda d: d["rules"][0].pop("text"), "$.rules[0]"),
        (lambda d: d["scopes"][1].update(when={"area": {"like": "bill"}}), "$.scopes[1].when.area"),
        (lambda d: d["scopes"][1].update(id="Billing!"), "$.scopes[1].id"),
        (lambda d: d.update(version=-1), "$.version"),
    ],
)
def test_shape_errors_carry_the_json_path(raw: dict[str, Any], mutate: Any, path: str) -> None:
    mutate(raw)
    with pytest.raises(PlaybookError) as caught:
        parse_playbook(raw)
    assert caught.value.path == path


@pytest.mark.parametrize(
    ("mutate", "path", "words"),
    [
        (lambda d: d["scopes"].pop(0), "$.scopes", "global"),
        (lambda d: d["scopes"][2].update(parent="nowhere"), "$.scopes[2].parent", "unknown parent"),
        (lambda d: d["scopes"][1].pop("parent"), "$.scopes[1]", "needs a parent"),
        (
            lambda d: d["scopes"].append({"id": "billing", "parent": "global"}),
            "$.scopes[5].id",
            "duplicate",
        ),
        (lambda d: d["rules"].append(dict(d["rules"][0])), "$.rules[8].id", "duplicate"),
        (lambda d: d["rules"][0].update(scope_id="ghost"), "$.rules[0].scope_id", "unknown scope"),
        (lambda d: d["scopes"][0].update(parent="billing"), "$.scopes[0]", "global scope"),
    ],
)
def test_reference_errors_are_caught(
    raw: dict[str, Any], mutate: Any, path: str, words: str
) -> None:
    mutate(raw)
    with pytest.raises(PlaybookError) as caught:
        parse_playbook(raw)
    assert caught.value.path == path
    assert words in str(caught.value)


def test_a_parent_loop_is_rejected(raw: dict[str, Any]) -> None:
    raw["scopes"] += [
        {"id": "a", "parent": "b"},
        {"id": "b", "parent": "a"},
    ]
    with pytest.raises(PlaybookError, match="parent loop"):
        parse_playbook(raw)


def test_a_missing_file_is_a_playbook_error(tmp_path: Path) -> None:
    with pytest.raises(PlaybookError, match="cannot read"):
        load_playbook(tmp_path / "absent.yaml")


# --- matcher ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("predicate", "facts", "expected"),
    [
        (None, {}, True),
        ({"area": "billing"}, {"area": "billing"}, True),
        ({"area": "billing"}, {"area": "BILLING"}, True),  # strings compare case-insensitively
        ({"area": "billing"}, {"area": "sales"}, False),
        ({"area": "billing"}, {}, False),  # a missing fact never satisfies a test
        ({"area": {"eq": "billing"}}, {"area": "billing"}, True),
        ({"area": {"eq": "billing"}}, {"area": ["billing"]}, False),  # eq is for scalars
        ({"severity": {"in": ["high", "critical"]}}, {"severity": "critical"}, True),
        ({"severity": {"in": ["high", "critical"]}}, {"severity": "low"}, False),
        ({"tags": {"contains": "outage"}}, {"tags": ["login", "Outage"]}, True),
        ({"tags": {"contains": "outage"}}, {"tags": "outage"}, True),  # a scalar is a one-item list
        ({"tags": {"contains": "outage"}}, {"tags": ["login"]}, False),
        ({"seats": 5}, {"seats": 5}, True),
        ({"paid": True}, {"paid": True}, True),
        (
            {"all": [{"area": "billing"}, {"intent": "refund"}]},
            {"area": "billing", "intent": "refund"},
            True,
        ),
        ({"all": [{"area": "billing"}, {"intent": "refund"}]}, {"area": "billing"}, False),
        ({"any": [{"area": "billing"}, {"intent": "refund"}]}, {"intent": "refund"}, True),
        ({"any": [{"area": "billing"}, {"intent": "refund"}]}, {}, False),
        ({"not": {"plan": "free"}}, {"plan": "pro"}, True),
        ({"not": {"plan": "free"}}, {}, True),  # not(missing) holds
        ({"not": {"plan": "free"}}, {"plan": "free"}, False),
        ({"area": "billing", "intent": "refund"}, {"area": "billing", "intent": "other"}, False),
    ],
)
def test_matcher(predicate: Any, facts: dict[str, Any], expected: bool) -> None:
    assert matches(predicate, facts) is expected


@pytest.mark.parametrize(
    ("facts", "scopes"),
    [
        ({}, ["global"]),
        ({"area": "billing"}, ["billing", "global"]),
        ({"area": "billing", "intent": "refund"}, ["billing-refunds", "billing", "global"]),
        ({"area": "billing", "intent": "refund", "plan": "free"}, ["billing", "global"]),
        ({"intent": "refund"}, ["global"]),  # a child never matches without its parent
        ({"area": "billing", "intent": "dispute"}, ["billing", "global"]),  # candidate scope
        (
            {"area": "billing", "intent": "refund", "severity": "high"},
            ["billing-refunds", "billing", "outages", "global"],
        ),
    ],
)
def test_matched_scopes_follow_the_parent_chain(facts: dict[str, Any], scopes: list[str]) -> None:
    assert matched_scopes(load_playbook(FIXTURE), facts) == scopes


@pytest.mark.parametrize(
    ("predicate", "facts"),
    [
        ({"severity": {"in": ["high"]}}, {"severity": ["high"]}),
        ({"severity": {"in": ["high"]}}, {"severity": {"level": "high"}}),
        ({"area": "billing"}, {"area": {"name": "billing"}}),
        ({"tags": {"contains": "x"}}, {"tags": [{"x": 1}, ["x"]]}),
        ({"paid": True}, {"paid": 1}),
        ({"seats": 1}, {"seats": True}),
        ({"plan": {"in": [1, "pro"]}}, {"plan": True}),
    ],
)
def test_odd_facts_fail_the_test_and_never_raise(predicate: Any, facts: dict[str, Any]) -> None:
    assert matches(predicate, facts) is False


def test_the_selection_module_is_not_shadowed() -> None:
    import importlib  # noqa: PLC0415

    module = importlib.import_module("navigator_orchestrator.ace.selection")
    assert callable(module.select)


def test_several_shape_errors_report_the_earliest(raw: dict[str, Any]) -> None:
    for index in (2, 10):
        while len(raw["rules"]) <= index:
            raw["rules"].append({**raw["rules"][0], "id": f"X-{len(raw['rules'])}"})
        raw["rules"][index]["kind"] = "maybe"
    with pytest.raises(PlaybookError) as caught:
        parse_playbook(raw)
    assert caught.value.path == "$.rules[2].kind"


# --- selection --------------------------------------------------------------


def test_selection_is_most_specific_first_then_net_helpfulness() -> None:
    assert _ids({"area": "billing", "intent": "refund"}) == ["R-4", "R-3", "R-2", "R-1"]


def test_global_rules_always_apply() -> None:
    assert _ids({"area": "sales"}) == ["R-1"]


def test_retired_and_candidate_rules_are_never_selected() -> None:
    chosen = _ids({"area": "billing", "intent": "refund", "severity": "critical"})
    assert "R-5" not in chosen and "R-6" not in chosen


def test_rules_under_a_candidate_scope_are_never_selected() -> None:
    assert "R-8" not in _ids({"area": "billing", "intent": "dispute"})


def test_budgets_drop_the_least_specific_rules_first() -> None:
    assert _ids({"area": "billing", "intent": "refund"}, max_rules=2) == ["R-4", "R-3"]
    budget = len("Avoid promising a refund in the routing note.") + 5
    assert _ids({"area": "billing", "intent": "refund"}, max_chars=budget) == ["R-4"]


def test_a_caller_cannot_loosen_the_playbooks_budget(raw: dict[str, Any]) -> None:
    raw["select"] = {"max_rules": 1}
    playbook = parse_playbook(raw)
    assert len(select(playbook, {"area": "billing"}, max_rules=5).rules) == 1


def test_selection_is_deterministic(raw: dict[str, Any]) -> None:
    shuffled = copy.deepcopy(raw)
    shuffled["rules"].reverse()
    shuffled["scopes"] = [shuffled["scopes"][0], *reversed(shuffled["scopes"][1:])]
    facts = {"area": "billing", "intent": "refund", "severity": "high"}
    a = select(parse_playbook(raw), facts).as_dict()
    b = select(parse_playbook(shuffled), facts).as_dict()
    assert a == b


# --- CLI --------------------------------------------------------------------


def test_cli_validate(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["ace", "validate", str(FIXTURE)]) == 0
    assert "support-desk/ticket-routing v3: 5 scopes, 8 rules (6 active)" in capsys.readouterr().out


def test_cli_validate_reports_the_path(
    tmp_path: Path, raw: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    raw["rules"][1]["status"] = "maybe"
    bad = tmp_path / "bad.yaml"
    bad.write_text(yaml.safe_dump(raw), encoding="utf-8")
    assert main(["ace", "validate", str(bad)]) == 2
    assert "$.rules[1].status" in capsys.readouterr().err


def test_cli_select_inline_facts(capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["ace", "select", "--playbook", str(FIXTURE), "--facts", '{"area": "billing"}'])
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["scopes"] == ["billing", "global"]
    assert [r["id"] for r in out["rules"]] == ["R-2", "R-1"]
    assert out["playbook"] == {"workflow": "support-desk", "task": "ticket-routing", "version": 3}


def test_cli_select_facts_file_and_budget(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    facts = tmp_path / "case.yaml"
    facts.write_text("area: billing\nintent: refund\n", encoding="utf-8")
    code = main(
        ["ace", "select", "--playbook", str(FIXTURE), "--facts", str(facts), "--max-rules", "1"]
    )
    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["id"] for r in out["rules"]] == ["R-4"]
    assert out["dropped_by_budget"] == ["R-3", "R-2", "R-1"]


@pytest.mark.parametrize("facts", ['{"area": ', "[1, 2]"])
def test_cli_select_rejects_bad_facts(
    tmp_path: Path, facts: str, capsys: pytest.CaptureFixture[str]
) -> None:
    if not facts.startswith("{"):
        path = tmp_path / "facts.json"
        path.write_text(facts, encoding="utf-8")
        facts = str(path)
    assert main(["ace", "select", "--playbook", str(FIXTURE), "--facts", facts]) == 2
    assert "facts" in capsys.readouterr().err
