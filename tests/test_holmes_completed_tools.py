"""Check complete tool transcripts before indexing call IDs for local evidence."""

from copy import deepcopy

import pytest
from test_currency_draft import bound
from test_dispatch_comparison import _mixed
from test_service_log_followup import _PAY, _server, _source
from test_tool_followup_log import example

from scripts import dispatch_comparison
from triage import (
    checkout_markers,
    currency_draft,
    frontend_clock,
    holmes_io,
    log_claim_evidence,
    service_log_followup,
    trajectory,
)


def send(*ids):
    return {"role": "assistant", "tool_calls": [{"id": cid} for cid in ids]}


def reply(cid):
    return {"role": "tool", "tool_call_id": cid}


def test_issue_and_arrival_are_independent_across_batches():
    messages = [{"role": "system"}, send("a", "b"), reply("b"), send("c"), reply("c"), reply("a"), send()]
    before = deepcopy(messages)
    requests, replies = holmes_io.completed_tools(messages)
    assert list(requests) == ["a", "b", "c"]
    assert list(replies) == ["b", "c", "a"]
    assert requests["a"] is messages[1]["tool_calls"][0] and replies["a"] is messages[5]
    assert messages == before


@pytest.mark.parametrize(
    "history",
    [
        None,
        [],
        [None],
        [{}],
        [{"role": "assistant", "tool_calls": {}}],
        [send("a")],
        [send("a", "a"), reply("a")],
        [reply("a"), send("a")],
        [send("a"), reply("a"), reply("a")],
        [send("a"), reply("a"), send("a"), reply("a")],
        [send("a"), reply("b")],
        [send([])],
        [send("  ")],
        [send("a"), reply({})],
        [{"role": "assistant", "tool_calls": [1]}],
    ],
)
def test_no_last_write_wins_or_orphans(history):
    with pytest.raises(ValueError):
        holmes_io.completed_tools(history)


@pytest.mark.parametrize("role", ["user", "system", "developer", "tool"])
@pytest.mark.parametrize("batch", ["private-marker", [{"id": "a"}], [{}], False])
def test_only_an_assistant_can_issue_a_batch(role, batch):
    rows = [send("a"), {**reply("a"), "role": role, "tool_calls": batch}]
    if role != "tool":
        rows.append(reply("a"))
    with pytest.raises(ValueError) as error:
        holmes_io.completed_tools(rows)
    assert "private-marker" not in str(error.value)


def _extra(raw):
    req = next(m["tool_calls"][0] for m in raw["messages"] if m.get("tool_calls"))
    msg = next(m for m in raw["messages"] if m["role"] == "tool")
    msg["tool_calls"] = [deepcopy(req)]
    return req


@pytest.mark.parametrize(
    "conflict",
    [{}, {"tool_name": "unrelated"}, {"type": "invalid"}, {"images": ["x"]}, {"params": {"pod_name": "wrong"}}],
)
def test_reply_cannot_supply_a_clean_copy_of_a_conflicting_request(conflict):
    raw = bound()
    assert len(currency_draft.plan(raw)["edits"]) == 2
    req = _extra(raw)
    req.update(conflict)
    before = deepcopy(raw)
    assert currency_draft.plan(raw) is None
    for check in (checkout_markers.inspect, frontend_clock.inspect):
        with pytest.raises(ValueError):
            check(raw)
    assert raw == before


def test_followups_and_log_reviews_reject_conflicting_roles():
    raw = _source(_PAY, _server(_PAY))
    _extra(raw)
    with pytest.raises(ValueError):
        service_log_followup.inspect(raw, trajectory.review(raw), 1)
    raw = example()
    assert log_claim_evidence.audit(raw)["rows"]
    _extra(raw)
    assert log_claim_evidence.audit(raw) == {"state": "abstain", "rows": []}


def test_dispatch_audit_does_not_reconcile_a_second_request_in_a_reply():
    raw = _mixed()
    _extra(raw)
    with pytest.raises(ValueError):
        dispatch_comparison.audit(raw, static_checks=True)
