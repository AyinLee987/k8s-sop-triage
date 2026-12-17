"""Use the alert receiver's real chat envelope. No invented prompt version."""

from copy import deepcopy

import pytest
from test_alert_receiver import Clock, alert, receiver
from test_coach_experiment import _plain
from test_incident_overview import _page
from test_query_arguments_history import _control, _history
from test_trajectory_draft import load

from scripts import alert_receiver, review_queue
from triage import holmes_io, query_arguments, tool_outcome


def _chat(raw, alias="conversation_history"):
    return {"analysis": raw["result"], "tool_calls": raw["tool_calls"], alias: raw["messages"]}


def _record(raw):
    return alert_receiver._diagnosis(_chat(raw), {})


@pytest.mark.parametrize("alias", ["messages", "conversation_history", "both"])
@pytest.mark.parametrize("case", ["mixed", "jq", "table"])
def test_live_shape_is_saved_and_verified_once(tmp_path, case, alias):
    raw = _plain() if case == "mixed" else _history([case], [_control(case, rows=1)])
    expected = review_queue.local_entry(raw)
    chat = _chat(raw, "messages" if alias == "both" else alias)
    if alias == "both":
        chat["conversation_history"] = deepcopy(raw["messages"])
    before = deepcopy(chat)
    calls = []

    def reply(*_):
        calls.append(True)
        return chat

    rx = receiver(tmp_path, Clock(), reply)
    rx.offline_review = True
    _, name = rx.handle({"alerts": [alert()]}, inline=True)
    folder = tmp_path / name
    saved = load(folder / "incident.json")
    assert calls == [True] and chat == before
    assert not {"result", "prompt_version", "messages", "error"}.intersection(saved)
    assert saved["conversation_history"] == raw["messages"]
    assert holmes_io.problem(saved) == "missing_answer" and holmes_io.tool_history_problem(saved) is None
    assert review_queue.local_entry(saved) == expected
    assert query_arguments.inspect(saved) == query_arguments.inspect(raw)
    assert tool_outcome.review(saved) == tool_outcome.review(raw)
    text = _page(folder / "review")
    assert review_queue.first_visible(expected).strip() in text
    assert ("共 3 项" if case == "mixed" else "共 1 项") in text
    assert "参数与修正稿一致" in text


@pytest.mark.parametrize("key", ["messages", "conversation_history"])
@pytest.mark.parametrize("empty", [None, []])
def test_single_nonempty_chat_alias_survives_a_blank_companion(key, empty):
    raw = _plain()
    chat = _chat(raw)
    chat["messages"] = raw["messages"]
    chat[key] = empty
    assert review_queue.local_entry(chat) == review_queue.local_entry(raw)


@pytest.mark.parametrize(
    "key,bad",
    [
        ("prompt_version", "v3"),
        ("prompt_version", None),
        ("result", None),
        ("result", "invalid"),
        ("num_llm_calls", False),
        ("num_llm_calls", 99),
        ("num_compactions", 1),
        ("num_compactions", False),
        ("finish_reason", "length"),
        ("error", "failed"),
        ("metadata", {"finish_reason": "length"}),
        ("analysis", "different"),
        ("record_only", True),
        ("conversation_history", []),
    ],
)
def test_inconsistent_chat_does_not_gain_an_earliest_tool_claim(key, bad):
    raw = _record(_plain())
    raw[key] = bad
    assert not review_queue.first_visible(review_queue.local_entry(raw))
    assert query_arguments.inspect(raw)["state"] == "abstain"


def test_do_not_turn_unversioned_cli_input_into_a_chat():
    raw = _history(["table"])
    del raw["prompt_version"]
    assert query_arguments.inspect(raw)["state"] == "abstain"
    assert not review_queue.first_visible(review_queue.local_entry(raw))


def test_reject_disagreement_in_history_or_receipts():
    raw = _record(_history(["jq"]))
    raw["messages"] = deepcopy(raw["conversation_history"])
    raw["messages"][3]["content"] += "private-damage"
    assert holmes_io.tool_history_problem(raw) == "invalid_history"
    assert tool_outcome.review(raw) is None
    assert query_arguments.inspect(raw)["state"] == "abstain"
    del raw["messages"]
    raw["tool_calls"][0]["result"]["data"] = "private-damage"
    assert not review_queue.first_visible(review_queue.local_entry(raw))
