"""Offline coordinate mappings never provide input to a live drift decision."""

import json
from argparse import Namespace
from copy import deepcopy

import pytest
from test_decision_drift_cli import _pipe
from test_decision_filters import _later, _messages, _origin

from scripts import decision_drift as cli
from scripts import drift_positions as positions


def _sample():
    rows = _messages(_origin(), _later(other=True), _later(), batch=2)
    saved = [
        {"tool_name": "fetch_pod_logs", "tool_call_id": m["tool_call_id"]}
        for m in rows
        if m["role"] == "tool"
    ]
    return rows, saved


def test_same_tool_different_pods_reverse_without_reassigning_any_decision(monkeypatch):
    rows, saved = _sample()
    old = deepcopy((rows, saved))
    assert positions.positions(rows, saved) == (
        [1, 3, 2],
        {
            "runs": 1,
            "calls": 3,
            "changed": 2,
            "both_log": 2,
            "different_pod": 2,
            "changed_runs": 1,
        },
    )
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda args: [("case", rows)])
    args = Namespace(stdin=False, verify=True, archive_map=False)
    baseline = cli.collect(args)

    def histories():
        yield "case", rows, saved

    monkeypatch.setattr(positions.redecision, "histories", histories)
    args.archive_map = True
    checked = cli.collect(args)
    public = cli.render(checked)
    assert "#3（归档 #2）" in public and "#1（归档" not in public
    assert "private" not in json.dumps(checked) + public and "tool_call_id" not in public
    assert checked.pop("archive_comparison")["different_pod"] == 2
    assert checked["records"][0].pop("archive_by_issued") == [1, 3, 2]
    assert checked == baseline and old == (rows, saved)


def test_terminal_positions_are_mapped_by_issued_number_never_the_reply_ordinal(monkeypatch):
    from test_catalog_answer import live, route

    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [("case", [*live(), route()])])
    result = cli.collect(Namespace(stdin=False, verify=True))
    original = cli.render(result)
    row = result["records"][0]
    row["archive_by_issued"] = [2, 3, 1]
    result["archive_comparison"] = {}
    output = cli.render(result)
    for ref in ("image", "lists", "frontend"):
        entry = row["terminal"]["check"][ref]
        issued, reply = entry["issued"], entry["returned"]
        slot = row["archive_by_issued"][issued - 1]
        assert f"（调用 {issued}，回包 {reply}）" in original
        assert f"（调用 {issued}，回包 {reply}，归档 #{slot}）" in output
    assert "归档 #" not in original and output.count("归档 #") == 3
    assert positions.label("第 2 行（调用 2，回包 1）", [1, 2]) == "第 2 行（调用 2，回包 1）"


def test_archive_position_is_distinct_from_both_request_and_response_order():
    rows, saved = _sample()
    archive = [saved[2], saved[0], saved[1]]
    assert positions.positions(rows, archive)[0] == [2, 1, 3]
    assert positions.label("#1、#2、#3。", [2, 1, 3]) == "#1（归档 #2）、#2（归档 #1）、#3。"


@pytest.mark.parametrize(
    "damage", ["duplicate", "missing", "extra", "name", "receipt", "history", "unknown", "id"]
)
def test_unverified_mappings_fail_before_any_annotation(monkeypatch, damage):
    rows, saved = _sample()
    frozen = positions.digest(rows)
    if damage == "duplicate":
        saved[-1] = saved[0]
    elif damage == "missing":
        saved.pop()
    elif damage == "extra":
        saved.append({"tool_name": "fetch_pod_logs", "tool_call_id": "private"})
    elif damage == "name":
        saved[-1]["tool_name"] = "different"
    elif damage == "receipt":
        rows[1]["name"] = "different"
        frozen = positions.digest(rows)
    elif damage == "history":
        rows[-1]["content"] = "private"
    elif damage == "id":
        saved[-1]["tool_call_id"] = "private"
    monkeypatch.setattr(
        positions.redecision, "histories", lambda: [] if damage == "unknown" else [("case", rows, saved)]
    )
    result = [{"run": "case", "calls": 3}]
    with pytest.raises((ValueError, KeyError)):
        positions.attach(result, {"case": frozen})
    assert "archive_by_issued" not in result[0]


def test_standard_input_cannot_supply_archive_positions(monkeypatch, capsys):
    rows, _ = _sample()
    _pipe(monkeypatch, {"messages": rows, "compacted": False})
    with pytest.raises(SystemExit):
        cli.main(["--stdin", "--archive-map", "--json"])
    output = capsys.readouterr()
    assert not output.out and "private" not in output.err
