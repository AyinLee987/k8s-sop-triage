"""Paused calls do not re-enter the path for unsent assistant requests."""

import json
from copy import deepcopy

import pytest
from test_dispatch_draft_mixed import _mixed
from test_dispatch_review_cli import _invoke

from triage import dispatch_draft, dispatch_review

_MARKER = "private-resume-marker"


def _flag(messages, part, field, value):
    current = messages[-1]["tool_calls"]
    previous = next(m for m in messages[:-1] if m.get("tool_calls"))
    old = previous["tool_calls"][0]
    reply = next(m for m in messages if m["role"] == "tool")
    target = {
        "batch": messages[-1],
        "peer": current[0],
        "edited": current[1],
        "function": current[1]["function"],
        "peer_function": current[0]["function"],
        "old": old,
        "old_function": old["function"],
        "reply": reply,
    }[part]
    target[field] = value


@pytest.mark.parametrize(
    "part", ["batch", "peer", "edited", "function", "peer_function", "old", "old_function", "reply"]
)
@pytest.mark.parametrize(
    "field,value",
    [
        ("pending_frontend", True),
        ("pending_approval", True),
        ("approval_token", _MARKER),
        ("pending_approvals", [_MARKER]),
        ("pending_frontend_tool_calls", [_MARKER]),
    ],
)
def test_a_paused_or_stale_marker_rejects_all_copy_and_review_modes(part, field, value):
    messages, _ = _mixed()
    _flag(messages, part, field, value)
    before = deepcopy(messages)
    for strict in (True, False):
        review = dispatch_review.plan(messages, static_checks=strict)
        assert review == dispatch_review.Review("invalid")
        for limit in (True, False):
            draft = dispatch_draft.prepare(messages, projections_only=limit, static_checks=strict)
            assert draft == dispatch_draft.Draft("invalid")
            assert _MARKER not in repr((review, draft)) + json.dumps([review.summary(), draft.summary()])
    assert messages == before


@pytest.mark.parametrize("value", [None, False, 0, "", {}, []])
def test_malformed_resume_state_cannot_turn_a_paused_call_into_a_new_one(value):
    messages, _ = _mixed()
    _flag(messages, "peer", "approval_token", value)
    assert dispatch_draft.prepare(messages) == dispatch_draft.Draft("invalid")


def test_mentions_in_private_text_do_not_affect_chronology():
    messages, _ = _mixed()
    messages[-1]["content"] = json.dumps({k: _MARKER for k in dispatch_review._PAUSED})
    assert dispatch_draft.prepare(messages).positions == (2, 4, 5)


def test_cli_drops_all_earlier_output_on_a_late_paused_batch(tmp_path):
    messages, _ = _mixed()
    _flag(messages, "peer", "pending_approval", True)
    _flag(messages, "peer", "approval_token", _MARKER)
    proc = _invoke(tmp_path, messages, "--static-checks", "--json")
    assert proc.returncode == 2 and not proc.stdout and proc.stderr.strip()
