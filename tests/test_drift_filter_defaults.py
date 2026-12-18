"""Omitted bounds do not change the proof that the two explicit filters conflict."""

import json
from copy import deepcopy

import pytest
from drift_filter_defaults_controls import _windows
from test_decision_drift import _check, _requests
from test_decision_filters import _messages, _origin
from test_decision_log_time import _END

from scripts import decision_drift as cli
from triage import decision_drift, drift_prompt, log_filter_guard

_CONFLICT = {
    "namespace": "boutique",
    "pod_name": "frontend-synthetic",
    "filter": "TIMEOUT|retry",
    "exclude_filter": "time|RETRY",
}


@pytest.mark.parametrize("window", list(_windows()))
def test_all_supported_windows_keep_the_same_draft_proof_and_parallel_ties(window):
    params = {**_CONFLICT, **window}
    other = {**params, "namespace": "payments", "pod_name": "ledger-0"}
    message = _requests(("x", params), ("y", {**params, "exclude_filter": "retry"}), ("z", other))
    report = _check([message])
    cli._check_steps([message], report)
    assert [(e["turn"], e["issued"], e["kind"], e["prior"]) for e in report["first"]] == [
        (1, i, "empty_by_construction", []) for i in (1, 3)
    ]
    assert report["first_preview"] is None and "filter_checks" not in report
    if len(params) < 7:
        assert log_filter_guard.classify(params) == "unsupported"


@pytest.mark.parametrize("key", ["namespace", "pod_name", "filter", "exclude_filter"])
def test_neither_source_nor_filters_can_be_invented(key):
    params = dict(_CONFLICT)
    del params[key]
    assert not _check([_requests(("select", params))])["first"]


@pytest.mark.parametrize(
    "patch",
    [
        {"limit": True},
        {"limit": 0},
        {"namespace": "invalid/path"},
        {"pod_name": "bad.name."},
        {"start_time": "-bad"},
        {"start_time": "2025-01-01T00:00:00Z"},
        {"end_time": "2025-01-01T00:01:00Z"},
        {"unknown": None},
        {"exclude_filter": "time"},
        {"filter": "(timeout|retry)"},
        {"filter": "timeout|"},
    ],
)
def test_defaulting_cannot_override_scope_or_make_an_opaque_pattern_a_proof(patch):
    params = {**_CONFLICT, **patch}
    assert not _check([_requests(("select", params))])["first"]


def test_two_independent_violations_in_one_batch_remain_tied():
    message = _requests(("one", _CONFLICT), ("two", _END))
    info = _check([message])
    assert [e["issued"] for e in info["first_issue"]] == [1]
    assert [e["issued"] for e in info["first_with_time"]] == [1, 2]


@pytest.mark.parametrize("matched", [0, 2])
def test_draft_proof_is_not_authority_for_new_reply_annotations(matched):
    history = _messages(_origin(matched, limit=None))
    assert drift_prompt._prepare(history[:-1], 4096) is not None
    fn = history[0]["tool_calls"][0]["function"]
    params = json.loads(fn["arguments"])
    assert params.pop("limit") is None
    fn["arguments"] = json.dumps(params)
    original = deepcopy(history)
    report = decision_drift.locate(history, compacted=False)
    cli._check_steps(history, report)
    assert report["first_issue"][0]["turn"] == 1
    assert "filter_checks" not in report
    assert drift_prompt._prepare(history[:-1], 4096) is None
    assert history == original
