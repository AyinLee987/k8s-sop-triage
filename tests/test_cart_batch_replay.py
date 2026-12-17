"""Synthetic histories only. Never open a pilot trace in this test module."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_cart_focus_group import _REASON
from test_cart_gap_coach import filtered
from test_cart_reply_guards import _raw
from test_cart_rpc_review import example

from scripts import cart_batch_replay as replay


def _rows():
    return [example(_REASON, "private-" + str(i))[1] for i in range(6)]


def _check(result):
    if isinstance(result, dict):
        for value in result.values():
            _check(value)
    elif isinstance(result, list):
        for value in result:
            _check(value)
    else:
        assert type(result) is int or result + ".json" in replay.trajectory_cost.FILES


def test_budget_is_shared_across_a_decision_and_only_the_previous_prefix_is_visible(monkeypatch):
    page = filtered(*_rows())
    raw = _raw(page, page)
    initial = deepcopy(raw)
    expected = [
        (raw["messages"][:i], budget)
        for i, message in enumerate(raw["messages"])
        if message["role"] == "assistant"
        for budget in range(5)
    ]
    observed = []
    preview = replay.cart_decision.preview

    def watch(prefix, *, budget):
        observed.append((deepcopy(prefix), budget))
        return preview(prefix, budget=budget)

    monkeypatch.setattr(replay.cart_decision, "preview", watch)
    result = replay.review(raw)
    assert observed == expected and raw == initial
    _check(result)
    assert [row["decision"] for row in result["rows"]] == [2, 3]
    for row in result["rows"]:
        assert [r["budget"] for r in row["by_budget"]] == list(range(5))
        assert [r["selected"] for r in row["by_budget"]] == [0, 1, 2, 3, 3]
        assert [r["covered"] for r in row["by_budget"]] == [0, 2, 4, 6, 6]
        assert [r["pending"] for r in row["by_budget"]] == [6, 4, 2, 0, 0]


@pytest.mark.parametrize("count,duplicates,redundant", [(6, 3, 0), (3, 0, 3)])
def test_parallel_pages_preserve_distinct_counts_despite_reordered_archives(count, duplicates, redundant):
    rows = _rows()
    raw = _raw(filtered(*rows), filtered(*rows[:count]))
    first, a, second, b, final = raw["messages"]
    first["tool_calls"].extend(second["tool_calls"])
    raw["messages"] = [first, b, a, final]
    expected = replay.review(raw)
    raw["tool_calls"].reverse()
    assert replay.review(raw) == expected
    (entry,) = expected["rows"]
    for option in entry["by_budget"]:
        assert option["positions"] == 6 + count
        assert option["targets"] == option["candidates"] == 6
        assert (option["duplicates"], option["redundant"]) == (duplicates, redundant)
        assert option["selected"] == min(3, option["budget"])


def test_prior_real_request_suppresses_only_that_candidate_and_never_backdates():
    rows = _rows()
    page = filtered(*rows)
    draft = replay.cart_decision.preview(_raw(page)["messages"][:-1], budget=1).queries[0]
    issued = filtered(*(rows[:2] * 3), include=draft.params["filter"])
    (prior,) = replay.review(_raw(issued, page))["rows"]
    (later,) = replay.review(_raw(page, issued))["rows"]
    assert prior["decision"] == 3 and later["decision"] == 2
    assert [prior["by_budget"][-1][k] for k in ("prior", "selected", "pending")] == [1, 2, 2]
    assert [later["by_budget"][-1][k] for k in ("prior", "selected", "pending")] == [0, 3, 0]


@pytest.mark.parametrize("damage", ["missing", "compressed", "orphan", "wrong_tool", "duplicate", "conflict"])
def test_incomplete_or_ambiguous_records_are_not_scored(damage):
    raw = _raw(filtered(*_rows()))
    if damage == "missing":
        raw["messages"].pop()
    elif damage == "compressed":
        raw["num_compactions"] = 1
    elif damage == "orphan":
        raw["messages"][1]["tool_call_id"] = "private"
    elif damage == "wrong_tool":
        raw["tool_calls"][0]["tool_name"] = "other"
    elif damage == "duplicate":
        raw["tool_calls"] *= 2
    else:
        raw["conversation_history"] = raw["messages"][:-1]
    with pytest.raises(ValueError, match="invalid learning investigation"):
        replay.review(raw)


@pytest.mark.parametrize("changes", [{"decision": True}, {"covered": "private"}, {"selected": 1}])
def test_a_free_form_or_inconsistent_summary_cannot_escape(monkeypatch, changes):
    info = {key: 0 for key in replay._COUNTS}
    info.update(decision=1, targets=1, pending=1, positions=1)
    monkeypatch.setattr(
        replay.cart_decision, "preview", lambda *a, **k: SimpleNamespace(summary={**info, **changes})
    )
    with pytest.raises(ValueError):
        replay._freeze([{"role": "assistant"}])


def test_audit_keeps_all_24_fixed_runs_and_counts_repeated_decisions_by_budget(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(replay.trajectory_cost, "DEFAULT", tmp_path)
    page = filtered(*_rows())
    for i, name in enumerate(replay.trajectory_cost.FILES):
        raw = _raw(page, page) if i == 0 else _raw(filtered(*_rows(), include="unrecognized"))
        (tmp_path / name).write_text(json.dumps(raw), encoding="utf8")
    dest = tmp_path / "summary.json"
    assert replay.main(["--out", str(dest)]) == 0
    report = json.loads(dest.read_text(encoding="utf8"))
    _check(report)
    assert "private" not in json.dumps(report)
    assert tuple(c["run"] + ".json" for c in report["checks"]) == replay.trajectory_cost.FILES
    summary = report["summary"]
    assert json.loads(capsys.readouterr().out) == summary
    assert (summary["runs"], summary["turns"], summary["requests"]) == (24, 49, 25)
    assert (summary["with_plan"], summary["decisions"], summary["at_final"]) == (1, 2, 1)
    assert [b["with_selection"] for b in summary["by_budget"]] == [0, 2, 2, 2, 2]
    assert [b["covered"] for b in summary["by_budget"]] == [0, 4, 8, 12, 12]


def test_cli_cannot_select_history_overwrite_or_publish_a_partial_report(tmp_path, monkeypatch, capsys):
    dest = tmp_path / "out.json"
    args = ["--out", str(dest)]
    monkeypatch.setattr(replay, "audit", lambda: pytest.fail("unexpected read"))
    with pytest.raises(SystemExit):
        replay.main([*args, "--source", "external"])
    dest.write_bytes(b"existing")
    with pytest.raises(SystemExit):
        replay.main(args)
    assert dest.read_bytes() == b"existing"

    def fail():
        raise ValueError("private")

    monkeypatch.setattr(replay, "audit", fail)
    other = tmp_path / "other.json"
    with pytest.raises(SystemExit):
        replay.main(["--out", str(other)])
    captured = capsys.readouterr()
    assert not captured.out and "private" not in captured.err and not other.exists()
