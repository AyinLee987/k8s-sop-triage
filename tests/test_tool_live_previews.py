"""Only unambiguous Service requests may produce live preview decisions."""

from copy import deepcopy

import pytest
from test_endpoint_query import BAD_IP, IP
from test_selector_dispatch_audit import _OMIT, _call, _prefix, _raw

from triage import dispatch_draft, tool_coach, tool_retry_context


@pytest.mark.parametrize("slot", [2, 4])
@pytest.mark.parametrize("where", ["request", "function"])
@pytest.mark.parametrize("value", ["OTHER", False, {}])
@pytest.mark.parametrize("omit", [_OMIT[0], _OMIT[-1]])
def test_no_competing_request_text_even_on_the_unsent_message(slot, where, value, omit):
    p = _prefix(omit, omit)
    req = p[slot]["tool_calls"][0]
    (req if where == "request" else req["function"])["content"] = value
    before = deepcopy(p)
    assert bool(tool_coach.advise(p[:-1])) == (slot == 4)
    draft = dispatch_draft.prepare(p, static_checks=True)
    assert draft.state == "invalid" and draft.message is None and before == p


@pytest.mark.parametrize("field", ["function_call", "custom", "approval_token", "pending_approvals"])
@pytest.mark.parametrize("slot", [2, 3])
def test_pending_authorization_or_dual_call_source_does_not_issue_advice(slot, field):
    p = _prefix()
    p[slot][field] = {"another": "call"}
    assert not tool_coach.advise(p[:-1])
    assert dispatch_draft.prepare(p, static_checks=True).state == "invalid"


@pytest.mark.parametrize("value", [None, ""])
def test_assistant_narration_is_allowed(value):
    p = _prefix()
    for slot in (2, 4):
        p[slot]["content"] = "Synthetic narration"
        req = p[slot]["tool_calls"][0]
        req["content"] = req["function"]["content"] = value
    assert len(tool_coach.advise(p[:-1])) == 1
    assert dispatch_draft.prepare(p, static_checks=True).state == "ready"


@pytest.mark.parametrize("first", _OMIT)
@pytest.mark.parametrize("second", _OMIT)
@pytest.mark.parametrize("same", [True, False])
def test_collision_only_warns_about_previews_not_issued_reads(first, second, same):
    second_expr = IP if same else IP.replace("ready:", "changed:")
    if not same:
        assert second_expr != IP
    raw = _raw([_call(IP, first, BAD_IP), _call(second_expr, second, BAD_IP)])
    messages = raw["messages"][:-1]
    before = deepcopy(messages)
    a, b = tool_coach.advise(messages)
    assert bool(a.params == b.params) == (same and first == second)
    rows = tool_retry_context.plan(messages)["issues"]
    assert len(rows) == 2
    for item in rows:
        assert item["shared"] == same and not item["prior"]
        assert item["route"] == ("compare_previews" if same else "review_preview")
    assert before == messages
