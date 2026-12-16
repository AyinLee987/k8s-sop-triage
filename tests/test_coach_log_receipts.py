"""Synthetic v2 log receipts in a mixed batch with reverse reply order."""

from copy import deepcopy

import pytest
from test_coach_experiment import COUNT, KEY, MODE, _plain, tagged

from triage import coach_experiment as verify
from triage import coach_feedback as feedback
from triage import grading_feedback as grading
from triage import holmes_io, tool_evidence

V2 = feedback.ARGUMENT_MODE


def _parts(raw):
    request = raw["messages"][2]["tool_calls"][2]
    reply = raw["messages"][3]
    client = raw["tool_calls"][2]
    assert request["id"] == reply["tool_call_id"] == client["tool_call_id"]
    assert client["tool_name"] == "fetch_pod_logs"
    return {
        "request": request,
        "function": request["function"],
        "reply": reply,
        "client": client,
        "result": client["result"],
    }


def _corrupt(part, key, *, visible):
    plain, raw = _plain(), tagged() | {KEY: V2}
    for data in (plain, raw):
        _parts(data)[part][key] = {} if key in ("params", "result") else "foreign"
    pieces = _parts(plain)
    request, reply, client = (pieces[name] for name in ("request", "reply", "client"))
    # A client-only conflict vetoes dispatch of advice without changing the earlier visible diagnosis.
    assert bool(feedback.hint(request, reply, mode=V2)) is not visible
    assert not feedback.supports_hint(request, reply, client, mode=V2)
    return raw


def _reject(raw):
    before = deepcopy(raw)
    assert verify.check(raw, V2) == ("invalid_coach_feedback", None)
    with pytest.raises(ValueError):
        grading.verified_assignment(raw)
    assert before == raw


@pytest.mark.parametrize("mode", [MODE, V2])
@pytest.mark.parametrize("aliases", [False, True])
def test_missing_or_consistent_optional_identities_preserve_all_three_hints(mode, aliases):
    raw = tagged() | {KEY: mode}
    expected = _plain()
    if aliases:
        for data in (raw, expected):
            parts = _parts(data)
            client = parts["client"]
            for part in parts.values():
                part.update(
                    tool_call_id=client["tool_call_id"], name=client["tool_name"], tool_name=client["tool_name"]
                )
            parts["result"]["role"] = "tool"
    raw["tool_calls"].reverse()
    assert verify.check(raw, mode) == (None, 3)
    assert grading.verified_assignment(raw) == {KEY: mode, COUNT: 3}
    assert holmes_io.evidence_history(raw) == expected["messages"]


@pytest.mark.parametrize(
    "part,key",
    [
        ("request", "name"),
        ("request", "tool_name"),
        ("request", "tool_call_id"),
        ("function", "tool_name"),
        ("function", "tool_call_id"),
        *((part, field) for part in ("request", "function", "reply") for field in ("params", "result")),
        *((part, field) for part in ("request", "function") for field in (feedback.KEY, "endpoint_query_hint")),
        ("reply", "endpoint_query_hint"),
    ],
)
def test_only_the_conflicting_visible_log_reply_is_masked(part, key):
    raw = _corrupt(part, key, visible=True)
    _reject(raw)
    expected = deepcopy(raw["messages"])
    expected[3]["content"] = tool_evidence._META
    expected[4:6] = _plain()["messages"][4:6]
    assert holmes_io.evidence_history(raw) == expected


@pytest.mark.parametrize(
    "part,key",
    [
        ("client", "params"),
        ("client", "endpoint_query_hint"),
        ("result", "name"),
        ("result", "role"),
        ("result", "result"),
        ("result", "endpoint_query_hint"),
    ],
)
def test_archive_conflict_rejects_the_count_without_rewriting_visible_messages(part, key):
    raw = _corrupt(part, key, visible=False)
    _reject(raw)
    assert holmes_io.evidence_history(raw) == _plain()["messages"]
