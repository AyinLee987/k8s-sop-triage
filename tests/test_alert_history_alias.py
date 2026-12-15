"""Chat transcript aliases must preserve the evidence used for local alert review."""

import json
from copy import deepcopy

import pytest
from test_alert_receiver import Clock, alert, ar, receiver
from test_alert_review import response


@pytest.mark.parametrize("alias", ["messages", "conversation_history", "both"])
def test_one_canonical_history_reaches_local_review(tmp_path, alias):
    chat = response()
    history = chat.pop("conversation_history")
    if alias != "conversation_history":
        chat["messages"] = deepcopy(history)
    if alias != "messages":
        chat["conversation_history"] = history
    rx = receiver(tmp_path, Clock(), lambda *_: chat)
    rx.offline_review = True
    _, name = rx.handle({"alerts": [alert()]}, inline=True)
    folder = tmp_path / name
    saved = json.loads((folder / "incident.json").read_bytes())
    assert "error" not in saved and "messages" not in saved
    assert saved["conversation_history"] == history
    (packet,) = (folder / "review/packets").glob("*.json")
    assert len(json.loads(packet.read_bytes())["trace"]["events"]) == 1
    assert "PRIVATE" not in packet.read_text(encoding="utf8")


@pytest.mark.parametrize("empty", [None, []])
@pytest.mark.parametrize("alias", ["messages", "conversation_history"])
def test_empty_chat_alias_does_not_hide_the_other_history(empty, alias):
    chat = response()
    history = chat["conversation_history"]
    chat["messages"] = history
    chat[alias] = empty
    assert ar._diagnosis(chat, ar.usage(chat))["conversation_history"] == history
    chat.update(messages=empty, conversation_history=empty)
    assert ar._diagnosis(chat, ar.usage(chat))["answer"] == json.loads(chat["analysis"])


@pytest.mark.parametrize(
    "field,left,right", [("content", "PRIVATE", "OTHER"), ("token_count", 1, True)]
)
def test_conflicting_histories_keep_costs_and_block_conclusions(
    tmp_path, field, left, right
):
    chat = response()
    chat["messages"] = deepcopy(chat["conversation_history"])
    chat["messages"][1][field] = left
    chat["conversation_history"][1][field] = right
    chat["metadata"]["costs"]["total_cost"] = 0.01
    rx = receiver(tmp_path, Clock(), lambda *_: chat)
    rx.offline_review = True
    _, name = rx.handle({"alerts": [alert()]}, inline=True)
    folder = tmp_path / name
    saved = json.loads((folder / "incident.json").read_bytes())
    start, finish = rx.events_since()
    assert start["event"] == "start" and finish["event"] == "finish"
    assert finish["error"] == saved["error"] == "HolmesGPT: invalid_history"
    assert (
        finish["usage"]
        == saved["usage"]
        == {"total_tokens": 37, "total_cost": 0.01, "cny_estimate": 0.0}
    )
    assert not finish["root_causes"] and not (folder / "review").exists()
    assert not {
        "messages",
        "conversation_history",
        "analysis",
        "answer",
        "tool_calls",
    }.intersection(saved)
    assert "PRIVATE" not in str((saved, finish))
