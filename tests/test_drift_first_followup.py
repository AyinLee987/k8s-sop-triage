"""Bounded views of one earliest batch, without reading later messages or rerunning a tool."""

import json
from copy import deepcopy

import pytest
from test_decision_drift_cli import _pipe
from test_decision_filters import _later, _messages, _origin
from test_decision_series import EXACT, _pending, root
from test_drift_endpoint_changes import _NUMBER, _VALUES, CORRECT, _bad
from test_drift_example import _demo
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, query
from test_table_dispatch import _reduced, _service
from test_tool_followup_log import example
from test_tool_localization_query import _raw

from scripts import decision_drift as cli

_OPTS = ["--first-verified", "--followup"]


def _read(h, monkeypatch, capsys, stop=None):
    args = ["--stdin", "--verify", *_OPTS]
    if stop is not None:
        args.extend(["--through-turn", str(stop)])

    def run(opts):
        _pipe(monkeypatch, {"messages": h, "compacted": False})
        cli.main(opts)
        return capsys.readouterr().out

    text = run(args)
    rendered = run([*args, "--json"])
    linked = json.loads(rendered)
    old = json.loads(run([x for x in args if x != "--followup"] + ["--json"]))
    links = linked["records"][0].pop("followups")
    assert linked == old
    for token in (
        "synthetic-test-value",
        "peers",
        "members",
        "tool_call_id",
        "jq_expr",
        "private",
        "PATTERN",
    ):
        assert token not in text + rendered
    return links, text


def test_step_when_choice_changes_precedes_step_when_evidence_arrives(monkeypatch, capsys):
    h = _raw([_bad(_NUMBER)], [query(CORRECT, _VALUES)])["messages"]
    before = deepcopy(h)
    links, text = _read(h, monkeypatch, capsys, 1)
    assert not links and "没有足够证据" in text
    [draft], text = _read(h, monkeypatch, capsys, 2)
    assert draft["issued"] == 1 and draft["changes"][0]["issued"] == 2
    assert draft["changes"][0]["loss"]["omitted_nested_ports"] == ["port_number"]
    assert "single_page" not in draft and "第 2 轮 #2 改为直接读取地址" in text and "已见地址" not in text
    assert _read(h[:-2] + [None], monkeypatch, capsys, 2) == ([draft], text)
    [later], text = _read(h, monkeypatch, capsys, 3)
    assert later["changes"] == draft["changes"] and later["single_page"]["issued"] == [2]
    assert "第 3 轮从 #2 仅补回部分字段" in text and "仍未核实端口号" in text
    assert before == h


def test_tied_actions_keep_their_own_later_requests_and_archive_positions():
    h = _raw([query(IP, err=BAD_IP), _service()], [_reduced(), query(ADDRESS, OK)])["messages"]
    for i in (3, 6):
        h[i : i + 2] = reversed(h[i : i + 2])
    report = cli.decision_drift.locate(h, compacted=False)
    assert report is not None
    cli._check_steps(h, report)
    doc = {"records": [dict(report, run="sample", archive_by_issued=[2, 1, 4, 3])], "checked_prefixes": True}
    before = deepcopy(doc)
    result = cli._compact_verified(doc, followup=True)
    assert doc == before
    a, b = result["records"][0]["followups"]
    assert (a["issued"], a["archive"], b["issued"], b["archive"]) == (1, 2, 2, 1)
    assert "changes" not in a and "single_page" not in b
    assert a["single_page"]["pages"][0]["archive"] == 3
    assert b["changes"][0]["archive"] == 4
    text = cli._render_verified(result, doc)
    assert "已见地址" in text and "ready 别名不能证明" in text
    assert "#4（归档 #3）" in text and "#3（归档 #4）" in text and "本次删去了原表" in text


def test_no_retroactive_credit_for_concurrent_query_or_ambiguous_change(monkeypatch, capsys):
    h = _raw([query(IP, err=BAD_IP), query(ADDRESS, OK)])["messages"]
    [row], text = _read(h, monkeypatch, capsys)
    assert "single_page" not in row and "尚未核实" in text
    h = _raw([_bad(_NUMBER), _bad(_NUMBER.replace("members", "items"))], [query(CORRECT)])["messages"]
    links, _ = _read(h, monkeypatch, capsys)
    assert len(links) == 2 and all("changes" not in r for r in links)


def test_log_milestones_are_visible_only_when_received(monkeypatch, capsys):
    h = _messages(_origin(0), _later("unrelated"), _later())
    [draft], _ = _read(h, monkeypatch, capsys, 2)
    check = draft["filter_check"]
    assert check["first_query"] == [2] and not check["first_rows"] and "page" not in check["later"][0]
    [first], text = _read(h, monkeypatch, capsys, 3)
    assert first["filter_check"]["first_rows"] == [2] and not first["filter_check"]["first_match"]
    assert "#3 显示" not in text
    [full], text = _read(h, monkeypatch, capsys, 4)
    assert full["filter_check"]["first_match"] == [3] and "第 4 轮 #3 显示" in text


def test_standalone_receipt_and_terminal_without_tool(tmp_path, monkeypatch, capsys):
    h = example()["messages"]
    text = _demo(tmp_path, *_OPTS, data={"messages": h, "compacted": False})
    assert "补回了匹配的日志" in text and "仅核实可见行" in text
    links, text = _read(
        [{"role": "user", "content": "private"}, _pending(root(explains=EXACT))], monkeypatch, capsys
    )
    assert not links and "中位" in text and "尚未核实" not in text


def test_requires_a_first_verified_view(capsys):
    with pytest.raises(SystemExit) as stop:
        cli.main(["--stdin", "--followup"])
    result = capsys.readouterr()
    assert stop.value.code == 2 and not result.out and "--followup requires --first-verified" in result.err
