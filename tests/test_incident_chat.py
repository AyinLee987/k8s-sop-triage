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


def _through_receiver(tmp_path, response):
    replies = []

    def reply(*_):
        replies.append(1)
        return response

    rx = receiver(tmp_path, Clock(), reply)
    rx.offline_review = True
    before = deepcopy(response)
    _, name = rx.handle({"alerts": [alert()]}, inline=True)
    folder = tmp_path / name
    saved = load(folder / "incident.json")
    assert replies == [1] and before == response
    assert saved["analysis"] == response["analysis"] and "error" not in saved
    assert saved["usage"] == alert_receiver.usage(response)
    return saved, _page(folder / "review")


@pytest.mark.parametrize("where", ["top", "metadata", "conflict"])
@pytest.mark.parametrize(
    "key,value",
    [
        ("num_compactions", 1),
        ("num_compactions", False),
        ("num_compactions", None),
        ("num_compactions", "private-counter"),
        ("num_llm_calls", 4),  # Four tools but three decisions.
        ("num_llm_calls", 3.0),
        ("num_llm_calls", None),
        ("num_llm_calls", 2**63),
    ],
)
@pytest.mark.parametrize("payment", [False, True])
def test_replay_guard_is_applied_before_saving_and_on_legacy_chat(tmp_path, where, key, value, payment):
    from test_incident_payment import _check, sample

    chat = _chat(sample() if payment else _plain())
    if payment:
        # The receiver expects an explicit confidence label.
        chat["conversation_history"][-1]["content"] = chat["analysis"] = chat["analysis"].replace(
            "0.88", '"high"'
        )
    chat["metadata"] = {"costs": {"total_tokens": 3333}}
    if where == "conflict":
        chat.update(num_llm_calls=3, num_compactions=0)
    target = chat if where == "top" else chat["metadata"]
    target[key] = value
    saved, text = _through_receiver(tmp_path, chat)
    if where == "top":
        assert key in saved
        if not holmes_io.valid_counter(value):
            assert saved[key] is None
    assert "private-counter" not in text
    assert "请先核查记录完整性" in text
    assert "最早能核对的工具问题" not in text
    assert not review_queue.first_visible(review_queue.local_entry(saved))
    assert query_arguments.inspect(saved)["state"] == "abstain"
    assert tool_outcome.review(saved) is None
    if payment:
        assert _check(saved) is None


@pytest.mark.parametrize("alias", ["messages", "conversation_history"])
@pytest.mark.parametrize("header", ["top", "metadata", "both", "neither"])
def test_valid_or_absent_counters_keep_valid_replay_and_separate_costs(tmp_path, header, alias):
    chat = _chat(_plain(), alias)
    fields = {"num_llm_calls": 3, "num_compactions": 0, "prompt_version": "v4"}
    chat["metadata"] = {"costs": {"num_llm_calls": 20, "total_tokens": 9001}}
    if header in ("top", "both"):
        chat.update(fields)
    if header in ("metadata", "both"):
        chat["metadata"].update(fields)
    saved, text = _through_receiver(tmp_path, chat)
    assert {k: saved[k] for k in fields if k in saved} == (fields if header in ("top", "both") else {})
    assert saved["usage"]["total_tokens"] == 9001
    assert "num_llm_calls" not in saved["usage"]
    assert "第 2 轮可见，共 3 项" in text and "参数与修正稿一致" in text


@pytest.mark.parametrize(
    "key,value",
    [
        ("prompt_version", None),
        ("prompt_version", "v3"),
        ("prompt_version", "private-version"),
        ("result", "private-result"),
        ("result", None),
        ("coach_feedback_mode", "private-mode"),
        ("endpoint_hint_count", 0),
        ("metadata", {"prompt_version": "v3"}),
        ("metadata", {"log_feedback_mode": None}),
    ],
)
def test_do_not_convert_other_modes_into_unversioned_chat(tmp_path, key, value):
    saved, text = _through_receiver(tmp_path, _chat(_plain()) | {key: value})
    assert "最早能核对的工具问题" not in text
    assert not review_queue.first_visible(review_queue.local_entry(saved))
    assert tool_outcome.review(saved) is None
    assert query_arguments.inspect(saved)["state"] == "abstain"
    assert "result" not in saved
    assert "private-" not in str(saved.get(key))
