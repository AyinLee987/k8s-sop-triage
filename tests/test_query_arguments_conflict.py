"""Conflicting synthetic envelopes cannot authorize a query edit or a retry match."""

import json

import pytest
from test_query_arguments_history import _control, _history, _inspect, _messages
from test_query_comparison import KIND, MISSING

from triage import coach_experiment, coach_feedback, query_arguments

_OTHER = {"kind": "services", "namespace": "elsewhere"}


@pytest.mark.parametrize("kind", ["table", "jq"])
@pytest.mark.parametrize(
    "location,patch",
    [
        ("request", {"name": "other"}),
        ("request", {"tool_name": "other"}),
        ("request", {"tool_call_id": "other"}),
        ("function", {"tool_name": "other"}),
        ("function", {"tool_call_id": "other"}),
        *((where, {"params": _OTHER}) for where in ("request", "function", "reply")),
        *((where, {"result": {"status": "error"}}) for where in ("request", "function", "reply")),
    ],
)
def test_no_preview_when_another_identity_or_payload_competes(kind, location, patch):
    raw = _history([kind, kind])
    request, reply = _messages(raw, 0)
    assert query_arguments.visible(request, reply) is not None
    part = {"request": request, "function": request["function"], "reply": reply}[location]
    part.update(patch)
    assert query_arguments.visible(request, reply) is None
    assert [row["call"] for row in _inspect(raw)] == [2]


@pytest.mark.parametrize("hint", ["tool_coach_hint", "endpoint_query_hint"])
def test_competing_hint_cannot_authorize_a_preview(hint):
    raw = _history(["jq"])
    request, reply = _messages(raw, 0)
    reply[hint] = "unverified"
    assert query_arguments.visible(request, reply) is None
    assert not query_arguments.inspect(raw)["rows"]


def _legacy(kind, diagnostic):
    raw = _history([kind])
    raw["coach_feedback_mode"] = coach_feedback.MODE
    request, reply = _messages(raw, 0)
    call = raw["tool_calls"][0]
    result = call["result"]
    body = json.loads(result["data"])
    text = json.dumps({**body, "stderr": diagnostic})
    reply["content"] = reply["content"].removesuffix(result["data"]) + text
    result["data"] = text
    return raw, request, reply, call


def test_pinned_jq_empty_kind_and_matching_optional_identity_remain_eligible():
    raw, request, reply, call = _legacy("jq", KIND + " ''.\n")
    request["tool_name"] = call["tool_name"]
    call["result"]["name"] = call["tool_name"]
    assert query_arguments.visible(request, reply) is not None
    assert len(_inspect(raw)) == 1


@pytest.mark.parametrize(
    "kind,diagnostic",
    [
        ("table", MISSING.replace('""', '"nodes"')),
        ("table", MISSING + " Error from server (Forbidden)"),
        ("jq", KIND + " nodes"),
        ("jq", KIND + ". Error from server (Forbidden)"),
    ],
)
def test_legacy_unresolved_kind_receipts_do_not_prove_a_missing_kind(kind, diagnostic):
    raw, request, reply, call = _legacy(kind, diagnostic)

    assert query_arguments.visible(request, reply) is None
    assert query_arguments.empty_receipt(request, reply, call)
    assert coach_feedback.hint(request, reply) is None
    assert coach_experiment.check(raw, coach_feedback.MODE) == (None, 0)
    assert _inspect(raw) == []


@pytest.mark.parametrize("kind", ["table", "jq"])
@pytest.mark.parametrize("damaged", [0, 1], ids=["proposal", "retry"])
@pytest.mark.parametrize(
    "patch", [{"params": _OTHER}, {"name": "other"}, {"role": "assistant"}, {"result": {}}]
)
def test_conflicting_archive_cannot_erase_a_visible_preview_or_confirm_a_link(kind, damaged, patch):
    raw = _history([kind], [_control(kind, rows=1)])
    request, reply = _messages(raw, 0)
    assert _inspect(raw)[0]["later"][0]["relation"] == "exact"
    call = raw["tool_calls"][damaged]
    part = call if "params" in patch else call["result"]
    part.update(patch)

    assert query_arguments.visible(request, reply) is not None
    rows = _inspect(raw)
    if damaged == 0:
        assert rows == []
    else:
        assert len(rows) == 1 and rows[0]["later"] == []
