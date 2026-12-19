"""Show a projection change at issue time without claiming that it has returned data."""

import json
from copy import deepcopy

import pytest
from test_drift_cutoff import _cut
from test_drift_stream_replay import _OFFLINE, _steps
from test_drift_verified_prompt import _boundaries
from test_endpoint_dispatch import CORRECT, MEMBERS, SECOND, _bad, _filtered
from test_endpoint_query import query
from test_endpoint_retry import BOTH
from test_query_comparison import entry
from test_table_dispatch import _prefix
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_stream_replay as replay
from triage import decision_drift

_NUMBER = BOTH.replace("p:.ports", "p:[.ports[]?|.port]")
_VALUES = [{"peers": ["synthetic-test-value"]}]
_CHANGE = {
    "turn": 2,
    "issued": 2,
    "prior_issued": 1,
    "prior_visible_from": 2,
    "address": "strings",
    "omitted_nested_ports": ["port_number"],
}


def test_projection_then_separate_receipt_not_an_extra_error(monkeypatch, capsys):
    h = _raw([_bad(_NUMBER)], [query(CORRECT, _VALUES)])["messages"]
    before = deepcopy(h)
    assert "endpoint_changes" not in _cut(h, 1, monkeypatch, capsys)
    step = _cut(h, 2, monkeypatch, capsys)
    assert step["endpoint_changes"] == [_CHANGE]
    assert "followup" not in step["errors"][0]
    draft = _cut(h, 2, monkeypatch, capsys, markdown=True)
    assert "第 2 轮 #2 改为直接读取地址" in draft and "在端点下查端口号" in draft
    assert "所属切片" in draft and "已见地址" not in draft
    full = _cut(h, 3, monkeypatch, capsys, markdown=True)
    assert "已见地址" in full and "仍未核实端口号" in full
    report = _cut(h, 3, monkeypatch, capsys)
    assert report["endpoint_changes"] == step["endpoint_changes"]
    assert [v["issued"] for v in decision_drift.verified_actions(report)] == [1]
    assert h == before
    for private in ("synthetic-test-value", "members", "peers", "jq_expr", ".endpoints", "tool_call_id"):
        assert private not in full + json.dumps(report)


@pytest.mark.parametrize(
    "expr,expected",
    [
        (BOTH, ["port_record"]),
        (_NUMBER, ["port_number"]),
        (
            _NUMBER.replace("|.port]", "|{n:.name,l4:.protocol,p:.port,h:.appProtocol}]"),
            ["port_number", "port_name", "protocol", "app_protocol"],
        ),
    ],
)
def test_target_comes_from_the_original_paths_not_aliases(expr, expected):
    h = _prefix([entry(), _bad(expr), entry()], [entry()], [query(CORRECT), query(".items[]|{ports}")])
    h[3:6] = reversed(h[3:6])
    current = decision_drift.pending(h, compacted=False)
    assert current["endpoint_changes"] == [
        dict(_CHANGE, turn=3, issued=5, prior_issued=2, omitted_nested_ports=expected)
    ]
    assert not decision_drift.verified_actions(current)
    report = decision_drift.locate(h, compacted=False)
    cli._check_steps(h, report)
    report["endpoint_changes"][0]["prior_issued"] = 1
    with pytest.raises(ValueError):
        cli._check_steps(h, report)


@pytest.mark.parametrize(
    "h",
    [
        _prefix([_bad(_NUMBER), _bad(_NUMBER.replace("members", "items"))], [query(CORRECT)]),
        _prefix([_bad(_NUMBER)], [query(".items[]|{unknown:.xyz}")], [query(CORRECT)]),
        _prefix([_bad(_NUMBER)], [query(SECOND, version="v1")], [query(CORRECT)]),
        _prefix([_bad(MEMBERS)], [query(CORRECT)]),
        _prefix([_bad(_NUMBER)], [query(SECOND)]),
        _prefix([_bad(_NUMBER)], [query(CORRECT.replace("{peers", "{ports,peers"))]),
        _prefix([_bad(_filtered(_NUMBER, "first"))], [query(_filtered(CORRECT, "second"))]),
        _prefix([query(_NUMBER)], [query(CORRECT)]),
    ],
)
def test_no_precise_claim_for_tied_uncertain_unchanged_or_unrelated_fields(h):
    step = decision_drift.pending(h, compacted=False)
    assert step is not None and "endpoint_changes" not in step


def test_independent_of_next_results_and_readable_before_first_attempt_is_retried():
    h = _raw([_bad(_NUMBER)], [query(CORRECT)])["messages"]
    batches = _boundaries(h)
    actor, _, first = next(batches)
    assert first
    actor, _, second = next(batches)
    assert not second and actor.current["endpoint_changes"] == [_CHANGE]
    assert actor.first_verified[0]["issued"] == 1
    assert "followup" not in decision_drift.locate(h, compacted=False)["errors"][0]


@pytest.mark.parametrize("turn", [0, True, 1, 2.0, 4])
def test_no_hidden_or_moved_stream_changes(turn):
    steps = _steps()
    steps[1][0]["endpoint_changes"] = [_CHANGE]
    expected = {**_OFFLINE, "endpoint_changes": [dict(_CHANGE, turn=turn)]}
    with pytest.raises(ValueError):
        replay.check(steps, expected)
