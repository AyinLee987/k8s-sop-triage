"""Manual truncation and --through-turn must provide the same evidence."""

import json
from argparse import Namespace
from copy import deepcopy

import pytest
from test_decision_drift import _requests
from test_decision_drift_cli import _pipe
from test_drift_ports import _history
from test_endpoint_port_fields import need, page
from test_endpoint_query import ITERATE, query
from test_log_filter_guard import CONFLICT
from test_tool_followup_log import example
from test_tool_localization_query import _raw

from scripts import decision_drift as cli


def _cut(h, stop, monkeypatch, capsys, *, markdown=False):
    _pipe(monkeypatch, {"messages": h, "compacted": False})
    args = ["--stdin", "--verify", "--through-turn", str(stop)]
    cli.main(args if markdown else [*args, "--json"])
    out = capsys.readouterr().out
    if markdown:
        return out
    result = json.loads(out)
    assert result["through_turn"] == result["summary"]["turns"] == stop
    return result["records"][0]


def test_no_later_reply_can_identify_the_earlier_port_source(monkeypatch, capsys):
    h = _history()
    before = deepcopy(h)
    a, b, c = [_cut(h, n, monkeypatch, capsys) for n in (1, 2, 3)]
    assert [len(row["port_checks"]) for row in (a, b, c)] == [1, 3, 4]
    assert len(a["errors"]) == 0 and len(b["errors"]) == 1 and len(c["errors"]) == 2
    assert b["port_checks"][-1]["prior_state"] == "ambiguous"
    assert c["port_checks"][-1]["state"] == "located"
    assert _cut(h[:-2] + [{"role": "unused", "content": "private"}], 2, monkeypatch, capsys) == b
    report = _cut(h, 2, monkeypatch, capsys, markdown=True)
    assert "截至第 2 轮" in report and "不能认定重犯" in report
    assert "只有端点内的端口遍历" not in report and "第 3 轮" not in report
    assert h == before


def test_receipt_recomputed_even_if_replaced_in_the_full_report(monkeypatch, capsys):
    h = _raw(
        [query(need("{port,protocol}"), err=ITERATE)],
        [page(".port", [8080]), page("{protocol}", [{"protocol": "TCP"}])],
        [page("{protocol,port}", [{"protocol": "TCP", "port": 8080}])],
    )["messages"]
    assert "followup" not in _cut(h, 2, monkeypatch, capsys)["errors"][0]
    earlier = _cut(h, 3, monkeypatch, capsys)["errors"][0]["followup"]
    assert earlier["issued"] == [2] and earlier["missing"] == ["protocol"]
    assert _cut(h, 4, monkeypatch, capsys)["errors"][0]["followup"]["issued"] == [4]


def test_batch_is_atomic_and_stdin_suffix_is_unused(monkeypatch, capsys):
    h = [_requests(("a", CONFLICT), ("b", CONFLICT)), None]
    assert [v["issued"] for v in _cut(h, 1, monkeypatch, capsys)["first"]] == [1, 2]


def test_pinned_source_takes_same_cut_before_verification(monkeypatch):
    h = example()["messages"]
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda args: [("example", h)])

    def result(n):
        return cli.collect(Namespace(verify=True, stdin=False, through_turn=n))

    assert result(1)["records"][0]["errors"] == []
    assert "followup" not in result(2)["records"][0]["errors"][0]
    assert result(3)["records"][0]["errors"][0]["followup"]["state"] == "full"
    actual = result(3)
    del actual["through_turn"]
    assert actual == result(None)
    for bad in (True, False, 0, -1, 4, "1", 1.0):
        with pytest.raises(ValueError):
            result(bad)


@pytest.mark.parametrize(
    "options",
    [
        ["--learn", "--through-turn", "1"],
        ["--run", "private", "--archive-map", "--through-turn", "1"],
        ["--stdin", "--through-turn", "0"],
        ["--stdin", "--through-turn", "2"],
        ["--stdin", "--through-turn", "1.5"],
    ],
)
def test_invalid_or_missing_cut_has_no_partial_output(options, monkeypatch, capsys):
    _pipe(monkeypatch, {"messages": [_requests(("private", CONFLICT))], "compacted": False})
    with pytest.raises(SystemExit) as error:
        cli.main(options)
    assert error.value.code == 2
    out = capsys.readouterr()
    assert not out.out and "private" not in out.err
