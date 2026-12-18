"""Earliest verifiable action vs first contradiction, receipt, and recovery."""

import json
from argparse import Namespace

import pytest
from test_cart_stream import _ARGS
from test_decision_drift import _check, _requests
from test_decision_drift_observer import _choose, _inspect, _model, _tools
from test_decision_series import EXACT, _pending, root
from test_log_arguments import broken
from test_log_filter_guard import CONFLICT
from test_tool_followup_log import example

from scripts import decision_drift as cli
from triage import decision_drift
from triage.decision_drift_observer import DriftObserver


def _request(text, name="fetch_pod_logs"):
    msg = _requests(("a", {}))
    msg["tool_calls"][0]["function"].update(arguments=text, name=name)
    return msg


@pytest.mark.parametrize("name", ["fetch_pod_logs", "kubernetes_jq_query", "kubernetes_tabular_query"])
def test_local_decoder_rejection_has_an_exact_untrusted_input_location(name):
    msg = _request('{\n "private": 1,\n "secret": }', name)
    found = _check([msg])
    assert (
        found["first_issue"]
        == found["syntax"]
        == [{"turn": 1, "issued": 1, "kind": "invalid_arguments", "prior": [], "line": 3, "column": 12}]
    )
    assert not found["first"] and not found["errors"]
    assert "secret" not in repr(found)


@pytest.mark.parametrize(
    "text",
    [
        "",
        " ",
        "{}",
        "null",
        "true",
        "[]",
        "42",
        '"missing"',
        '{"dup":1,"dup":2}',
        '{"n":NaN}',
        "[" * 40,
        '{"value":' + "9" * 5500 + "}",
        '{"namespace":"other","filter":"null"}',
    ],
)
def test_schema_or_resource_limits_are_not_parse_errors(text):
    checked = _check([_request(text)])
    assert not checked["syntax"] and not checked["first_issue"]


def test_custom_tools_are_not_assumed_to_use_the_same_parser():
    assert not _check([_request("{", name="my_text_adapter")])["first_issue"]


def test_parallel_conflict_and_parser_failure_are_jointly_first():
    msg = _requests(("one", CONFLICT), ("two", {}), ("three", CONFLICT))
    msg["tool_calls"][1]["function"]["arguments"] = broken()
    report = _check([msg])
    assert [r["issued"] for r in report["first_issue"]] == [1, 2, 3]
    assert [r["issued"] for r in report["first"]] == [1, 3]
    assert [r["issued"] for r in report["syntax"]] == [2]
    cli._check_steps([msg], report)


def test_recovery_and_later_numeric_conflict_cannot_move_the_first_issue(monkeypatch):
    rows = example()["messages"]
    rows[-1] = _pending(root(explains=EXACT))
    report = _check(rows)
    assert report["first_issue"] == report["syntax"]
    (bad,) = report["syntax"]
    assert bad["turn"] == bad["issued"] == 1 and bad["problem"] == "unquoted"
    assert report["errors"][0]["visible_from"] == 2
    assert report["errors"][0]["followup"]["visible_from"] == 3
    assert "followup" not in bad and "visible_from" not in bad
    assert report["first"][0]["turn"] == 3
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [(None, rows)])
    output = cli.collect(Namespace(stdin=False, verify=True))
    assert output["issues"] == {
        "invalid_arguments": 1,
        "syntax_earlier": 1,
        "syntax_only": 0,
        "with_issue": 1,
    }
    text = cli.render(output)
    assert text.index("无法按 JSON 解析") < text.index("中位数")
    assert "补回" in text and "private" not in text


def test_live_choice_keeps_frozen_first_issue_after_recovery():
    rows = example()["messages"]
    start = next(i for i, m in enumerate(rows) if m["role"] == "assistant")
    actor = DriftObserver(rows[:start], **_ARGS)
    first = None
    for i, msg in enumerate(rows):
        if msg["role"] != "assistant":
            continue
        model = _model(msg)
        _inspect(actor, model)
        assert actor.first_issue == []
        _choose(actor, rows[:i], model, tools=_tools())
        assert actor.current == decision_drift.pending(rows[: i + 1], compacted=False)
        if first is None:
            first = actor.first_issue
            assert first[0]["kind"] == "invalid_arguments"
        assert actor.first_issue == first and not actor.first
        actor.first_issue[0]["issued"] = 99
        assert actor.first_issue == first
        assert "private" not in json.dumps(actor.first_issue)
