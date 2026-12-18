"""Only the pinned log time check accepts the tool's complete default expansion."""

from __future__ import annotations

import json
from copy import deepcopy
from itertools import combinations

import pytest
from test_decision_log_time import _raw, _report, _time

from scripts import decision_drift as cli
from triage import decision_drift, tool_evidence

_SOURCE = {"namespace": "boutique", "pod_name": "frontend-synthetic"}
_OPTIONAL = {"filter": None, "exclude_filter": None, "limit": None, "start_time": None, "end_time": None}
_SENT = {**_SOURCE, "end_time": "null"}
_FILLED = {**_OPTIONAL, **_SENT}


def _history(sent, echo, *, decoded=False):
    h = _raw([_time(echo)], [_time(_FILLED)])["messages"][:-2]
    fn = h[2]["tool_calls"][0]["function"]
    fn["arguments"] = deepcopy(sent) if decoded else json.dumps(sent)
    return h


@pytest.mark.parametrize("key", ["end_time", "start_time"])
@pytest.mark.parametrize("expanded", [True, False])
def test_omission_cannot_delay_the_first_action_or_move_the_reply_earlier(key, expanded):
    sent = {**_SOURCE, key: "null"}
    echo = {**_OPTIONAL, **sent} if expanded else sent
    h = _history(sent, echo)
    first = _report(h[:3])
    assert [s["stage"] for s in first["time_checks"]] == ["draft"]
    report = _report(h)
    cli._check_steps(h, report)
    assert report["first_with_time"] == first["first_with_time"]
    draft, reply, retry = report["time_checks"]
    assert draft["turn"] == 1 and draft["fields"] == [key]
    assert reply["issued"] == 1 and reply["visible_from"] == 2
    assert retry["prior"] == ([1] if key == "end_time" else [])
    assert report["first_issue"] == []


@pytest.mark.parametrize("key", ["end_time", "start_time"])
@pytest.mark.parametrize("expanded", [True, False])
def test_request_envelope_still_requires_the_original_json_string(key, expanded):
    sent = {**_SOURCE, key: "null"}
    echo = {**_OPTIONAL, **sent} if expanded else sent
    h = _history(sent, echo, decoded=True)
    before = deepcopy(h)
    assert decision_drift.pending(h[:3], compacted=False) is None
    assert decision_drift.locate(h, compacted=False) is None
    assert h == before


def test_defaulting_does_not_leak_into_unrelated_evidence_rules():
    assert not tool_evidence.parameters_match("fetch_pod_logs", _SENT, _FILLED)
    h = _history(_SENT, _FILLED)
    reply = h[3]
    problem, _ = tool_evidence.unpack(
        reply["content"], _SENT, reply["tool_call_id"], "fetch_pod_logs", require_echo=True
    )
    assert problem == "echo_parameters"
    assert _report(h)["time_checks"][-1]["prior"] == [1]


def test_only_the_exact_echo_or_complete_set_of_defaults_can_be_cited():
    missing = sorted(set(_OPTIONAL) - _SENT.keys())
    for size in range(len(missing) + 1):
        for added in combinations(missing, size):
            h = _history(_SENT, {**_SENT, **dict.fromkeys(added)})
            report = _report(h)
            steps = report["time_checks"]
            assert steps[0]["issued"] == 1
            allowed = size in (0, len(missing))
            assert bool(steps[-1]["prior"]) == allowed and len(steps) == (3 if allowed else 2)


@pytest.mark.parametrize(
    "changed",
    [
        {"start_time": "-30"},
        {"filter": "null"},
        {"exclude_filter": "other"},
        {"limit": 1},
        {"limit": False},
        {"pod_name": "frontend-another"},
        {"extra": None},
        {"end_time": None},
    ],
)
def test_changed_echo_cannot_support_a_later_accusation(changed):
    h = _history(_SENT, {**_FILLED, **changed})
    draft, retry = _report(h)["time_checks"]
    assert draft["issued"] == 1 and not retry["prior"]


@pytest.mark.parametrize("key", ["filter", "exclude_filter", "start_time", "limit"])
def test_echo_may_not_drop_an_explicit_null(key):
    h = _history({**_SENT, key: None}, _SENT)
    first, second = _report(h)["time_checks"]
    assert first["fields"] == ["end_time"] and not second["prior"]


@pytest.mark.parametrize("key", ["namespace", "pod_name"])
def test_source_fields_have_no_default(key):
    sent = dict(_SENT)
    del sent[key]
    h = _history(sent, _FILLED)
    assert "time_checks" not in decision_drift.pending(h[:3], compacted=False)
    assert _report(h)["first_with_time"][0]["turn"] == 2


def test_omitted_filter_and_parallel_mismatch_keep_both_drafts_and_veto_repeat():
    first = dict(_FILLED)
    del first["exclude_filter"]
    h = _raw([_time(_FILLED), _time({**_FILLED, "exclude_filter": "different"})], [_time(_FILLED)])[
        "messages"
    ][:-2]
    for call in h[2]["tool_calls"]:
        call["function"]["arguments"] = json.dumps(first)
    for _ in range(2):
        report = _report(h)
        assert [s["issued"] for s in report["first_with_time"]] == [1, 2]
        steps = report["time_checks"]
        assert [s["issued"] for s in steps if s["stage"] == "reply"] == [1]
        assert not steps[-1]["prior"]
        h[3:5] = reversed(h[3:5])
