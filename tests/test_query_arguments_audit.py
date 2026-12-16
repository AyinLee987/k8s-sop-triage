"""Aggregate only temporary synthetic histories. No real investigation or grade is opened."""

import json

import pytest
from test_query_arguments import _FILTER, _LABEL
from test_query_arguments_history import _control, _history
from test_tool_localization_query import _table
from test_trajectory_cost import SECRET

from scripts import review_audit, trajectory_cost
from scripts import tool_localization_audit as audit


@pytest.fixture
def cohort(tmp_path, monkeypatch):
    # Reply #3 is shared by two issues in the first record. The second record
    # has its own #3. Its argument error and V1 finding tie on the first turn.
    records = [
        _history(["table", "table"], [_control("table", rows=1)]),
        _history(["jq", _table()], [_control("jq", expr=".spec.private-value", rows=1)]),
        _history(["table"], [_table()]),
        _history([_table()], ["jq"]),
        _history([_control("jq")]),
        {**_history(["jq"]), "num_compactions": 1},
    ]
    names = trajectory_cost.FILES[: len(records)]
    monkeypatch.setattr(trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(trajectory_cost, "FILES", names)
    monkeypatch.setattr(review_audit, "GRADES", tmp_path)
    for name, raw in zip(names, records, strict=True):
        (tmp_path / name).write_text(json.dumps(raw), encoding="utf8")
    return names


def test_optional_counts_separate_investigations_arguments_and_distinct_replies(cohort):
    original = audit.audit()
    assert "query_arguments" not in original
    result = audit.audit(query_arguments=True)
    extra = result.pop("query_arguments")
    assert result == original
    assert all(value not in json.dumps(extra) for value in (_FILTER, _LABEL, SECRET, "private-value"))
    checks = extra.pop("checks")
    assert [r["run"] + ".json" for r in checks] == list(cohort)
    assert all(r["version"] == 1 for r in checks)
    assert [r["first_vs_v1"] for r in checks] == ["new", "same_turn", "earlier", "later", None, None]
    assert [len(r["rows"]) for r in checks] == [2, 1, 1, 1, 0, 0]
    assert [r["state"] for r in checks[-2:]] == ["ready", "abstain"]
    assert extra == {
        "states": {"ready": 5, "abstain": 1},
        "with_candidates": 4,
        "by_field": {"filter_pattern": 3, "label_selector": 2},
        "first_vs_v1": {"new": 1, "same_turn": 1, "earlier": 1, "later": 1},
        "later": {"exact": 2, "changed_projection": 1},
        "distinct_replies": 2,
    }


def test_unavailable_v1_does_not_mean_new_or_change_the_candidate_denominator(cohort, monkeypatch):
    monkeypatch.setattr(audit.tool_localization, "locate", lambda _: audit.tool_localization._empty())
    extra = audit.audit(query_arguments=True)["query_arguments"]
    assert extra["first_vs_v1"] == {"unavailable": 4}
    assert [r["first_vs_v1"] for r in extra["checks"]] == ["unavailable"] * 4 + [None, None]


def test_cli_combines_options_without_printing_individual_checks(cohort, tmp_path, monkeypatch, capsys):
    for name in ("grades_final.json", "blind_key.json"):
        (tmp_path / name).write_text('{"runs":[]}', encoding="utf8")
    monkeypatch.setattr(review_audit, "match", lambda *_: {n: {"passed": False} for n in cohort})
    original = audit.audit(with_grades=True, tool_only=True, followups=True)
    path = tmp_path / "report.json"
    args = ["--out", str(path), "--query-arguments", "--tool-only", "--followups", "--with-grades"]
    assert audit.main(args) == 0
    saved = json.loads(path.read_bytes())
    extra = saved.pop("query_arguments")
    assert saved == original
    assert extra.pop("checks")
    summary = json.loads(capsys.readouterr().out)
    assert summary["query_arguments"] == extra
    assert "checks" not in json.dumps(summary) and SECRET not in json.dumps(summary)
