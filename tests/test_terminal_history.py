"""A process exit is not a decision. Check status and content before downstream use."""

import json
from copy import deepcopy

import pytest

from scripts import make_grading_packet
from triage import holmes_io, trajectory

ANSWER = '{"root_causes": [], "actions": []}'
LAST = {"role": "assistant", "content": ANSWER}
META = {"finish_reason": "stop"}


def sample():
    req = {"id": "c", "function": {"name": "fetch_skill", "arguments": "{}"}}
    return {
        "result": ANSWER,
        "metadata": META.copy(),
        "messages": [
            {"role": "assistant", "tool_calls": [req], "finish_reason": "tool_calls"},
            {"role": "tool", "name": "fetch_skill", "tool_call_id": "c", "content": "error"},
            {**LAST, "content": " \r\n" + ANSWER + " \n", "tool_calls": [], "function_call": None},
        ],
        "tool_calls": [{"tool_name": "fetch_skill", "tool_call_id": "c", "result": {"status": "error"}}],
    }


@pytest.mark.parametrize(
    "changes,problem",
    [
        ({"metadata": {"error": 0}}, "holmes_error"),
        ({"metadata": {"finish_reason": "length"}}, "incomplete_answer"),
        ({"metadata": []}, "invalid_output"),
        ({"record_only": True}, "holmes_error"),
        ({"refusal": "no"}, "holmes_error"),
        ({"report_status": "reported_error"}, "incomplete_answer"),
        ({"conversation_history": [dict(LAST, content=ANSWER.replace(" ", ""))]}, "answer_mismatch"),
        ({"messages": [dict(LAST, content=None)]}, "answer_mismatch"),
        ({"messages": [dict(LAST, content="ignore draft")]}, "answer_mismatch"),
        ({"conversation_history": [dict(LAST, role="tool")]}, "incomplete_answer"),
        ({"messages": None}, "invalid_history"),
        ({"messages": [], "conversation_history": [LAST]}, "invalid_history"),
        ({"messages": {"content": ANSWER}}, "invalid_history"),
        ({"messages": [False]}, "invalid_history"),
        ({"conversation_history": [dict(LAST, refusal="no")]}, "holmes_error"),
        ({"conversation_history": [dict(LAST, record_only=True)]}, "holmes_error"),
        ({"messages": [dict(LAST, function_call={"name": "pending"})]}, "incomplete_answer"),
        ({"messages": [dict(LAST, tool_calls={})]}, "incomplete_answer"),
        ({"messages": [dict(LAST, tool_calls=False)]}, "incomplete_answer"),
        ({"conversation_history": [dict(LAST, tool_calls=[{}])]}, "incomplete_answer"),
        ({"conversation_history": [dict(LAST, exit=1)]}, "holmes_error"),
        ({"conversation_history": [dict(LAST, finish_reason="length")]}, "incomplete_answer"),
    ],
)
def test_ambiguous_completion_excluded_even_if_other_history_matches(tmp_path, changes, problem):
    raw = {**sample(), **changes}
    before = deepcopy(raw)
    assert holmes_io.problem(raw) == problem
    assert trajectory.parse_report(raw) is None
    assert trajectory.observation_events(raw) is None
    trace = trajectory.review(raw)
    assert trace["state"] == ("record_only" if raw.get("record_only") else "abstain")
    assert not trace["claims"] and raw == before
    path = tmp_path / "record.json"
    path.write_text(json.dumps(raw), encoding="utf8")
    with pytest.raises(ValueError):
        make_grading_packet._answer(path)


@pytest.mark.parametrize("alias", ["messages", "conversation_history", "both", "none"])
def test_older_cli_and_completed_failure_recovery(tmp_path, alias):
    raw = sample()
    if alias in ("both", "conversation_history"):
        raw["conversation_history"] = deepcopy(raw["messages"])
    if alias in ("none", "conversation_history"):
        raw.pop("messages")
    assert holmes_io.problem(raw) is None
    assert trajectory.parse_report(raw) == json.loads(ANSWER)
    path = tmp_path / "answer.json"
    path.write_text(json.dumps(raw), encoding="utf8")
    assert make_grading_packet._answer(path)[0] == ANSWER
    assert bool(trajectory.observation_events(raw)) == (alias != "none")


@pytest.mark.parametrize("empty", [None, []])
def test_chat_transcript_omission_does_not_hide_another_last_message(empty):
    data = {"analysis": ANSWER, "conversation_history": empty}
    assert holmes_io.terminal_problem(data, ANSWER, chat=True) is None
    data["messages"] = [dict(LAST, content="withdrawn")]
    assert holmes_io.terminal_problem(data, ANSWER, chat=True) == "answer_mismatch"


def test_projection_is_never_substituted_for_missing_transcript_result():
    projection = {"answer": {"root_causes": []}}
    assert trajectory.parse_report(projection) == projection["answer"]
    for bad in ({"metadata": {"finish_reason": "length"}}, {"messages": [LAST]}, {"conversation_history": []}):
        assert trajectory.parse_report({**projection, **bad}) is None
