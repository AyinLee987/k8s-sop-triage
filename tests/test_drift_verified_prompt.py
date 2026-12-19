"""One model input for the just-completed batch. Never call a model or execute a command."""

from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_drift_observer import _choose, _inspect, _model, _rows, _tools
from test_decision_log_time import _time
from test_decision_ports import GUARDED, PARTIAL, _failure
from test_drift_columns import _bad as columns
from test_drift_first_verified import _example
from test_drift_selectors import _bad as selector
from test_endpoint_query import ADDRESS, BAD_IP, IP, query
from test_log_arguments import SECRET, broken
from test_tool_localization_query import _raw

from scripts import drift_prompt_replay as replay
from triage import decision_drift, drift_prompt
from triage.decision_drift_observer import DriftObserver


def _input(actor, messages, budget=1024):
    before = deepcopy((messages, actor.current, actor.first_verified))
    result = actor.next_verified_input(messages, compacted=False, max_added_bytes=budget)
    assert before == (messages, actor.current, actor.first_verified)
    return result


def _boundaries(history):
    turns = [i for i, m in enumerate(history) if m["role"] == "assistant"]
    actor = DriftObserver(history[: turns[0]], **_ARGS)
    report = decision_drift.locate(history, compacted=False)
    plan = replay._plan(report, verified=True)
    numbers = {}
    for t, i in enumerate(turns, 1):
        for req in history[i].get("tool_calls") or []:
            numbers[req["id"]] = len(numbers) + 1
        draft = _model(history[i])
        _inspect(actor, draft)
        assert _input(actor, history[:i]) is None
        _choose(actor, history[:i], draft, tools=_tools())
        assert actor.current
        if t == len(turns):
            assert _input(actor, history) is None
            return
        rows = history[: turns[t]]
        result = _input(actor, rows)
        assert bool(result) == (t + 1 in plan)
        replay._verify_input(rows, result or rows, numbers, plan.get(t + 1, {}))
        yield actor, rows, result


def _tails(rows, result):
    return [
        new["content"][len(old["content"]) :] for old, new in zip(rows, result, strict=True) if new != old
    ]


def test_last_receipt_identifies_a_tied_call_before_the_next_choice():
    messages = _example()["messages"]
    for i, row in enumerate(messages):
        row["token_count"] = 10 + i
    [(actor, rows, result)] = list(_boundaries(messages))
    metadata, address = _tails(rows, result)
    assert "第 1 轮发出 #2" in metadata and "依据草稿" in metadata and "第 2 列" in metadata
    assert "空列不能证明键不存在" in metadata
    assert "第 1 轮发出 #1" in address and "依据本次回包" in address and ".ip" in address
    assert not any(w in metadata + address for w in ("request-", "edge-", "boutique", "stderr"))
    assert all("token_count" not in m for m in result[-2:])
    assert result[:-2] == rows[:-2]
    assert actor.first_verified[0]["issued"] == 1  # terminal choice has now been observed


def test_input_does_not_depend_on_mutable_display_and_rejects_overflow_as_a_batch():
    actor, rows, result = next(_boundaries(_example()["messages"]))
    assert [v["issued"] for v in actor.first_verified] == [2]
    actor.current["metadata_checks"][0]["issued"] = 99
    size = sum(len(s.encode()) for s in _tails(rows, result))
    assert _input(actor, rows, size) == result
    for limit in [size - 1, 0, -1, True, 1024.0, "1024", None]:
        assert _input(actor, rows, limit) is None
    assert _input(actor, result) is None
    assert actor.next_log_input(result, compacted=False, max_added_bytes=1024) is None
    result[1]["tool_calls"].clear()
    assert len(rows[1]["tool_calls"]) == 2


@pytest.mark.parametrize("damage", ["id", "order", "missing", "signature", "counter", "prior", "marker"])
def test_incomplete_ambiguous_or_stale_content_never_changes_input(damage):
    actor, rows, _ = next(_boundaries(_example()["messages"]))
    assert actor.next_verified_input(rows, compacted=True, max_added_bytes=1024) is None
    if damage == "id":
        rows[-1]["tool_call_id"] = rows[-2]["tool_call_id"]
    elif damage == "order":
        rows[1]["tool_calls"].reverse()
    elif damage == "missing":
        rows.pop()
    elif damage == "signature":
        rows[-2]["signature"] = "signed"
    elif damage == "counter":
        rows[-2]["token_count"] = False
    elif damage == "prior":
        rows[0]["content"] += "changed"
    elif damage == "marker":
        rows[-1]["content"] += drift_prompt._MARK
    assert _input(actor, rows) is None


def test_list_content_must_not_be_extended_or_mutated_by_the_replay_checker():
    actor, rows, result = next(_boundaries(_example()["messages"]))
    rows[-2]["content"] = [{"type": "text", "text": "private"}]
    before = deepcopy(rows)
    assert _input(actor, rows) is None
    numbers = {req["id"]: n for n, req in enumerate(rows[1]["tool_calls"], 1)}
    plan = replay._plan(decision_drift.locate(_example()["messages"], compacted=False), verified=True)
    with pytest.raises(ValueError):
        replay._verify_input(rows, result, numbers, plan[2])
    assert rows == before


def test_bad_json_note_has_the_field_and_position_without_the_argument_value():
    h = _raw([_time()])["messages"]
    h[2]["tool_calls"][0]["function"]["arguments"] = broken()
    [(_, rows, result)] = list(_boundaries(h))
    [tail] = _tails(rows, result)
    assert "第 1 行" in tail and "filter" in tail and "缺少双引号" in tail and SECRET not in tail


def test_repeated_access_has_one_note_and_no_note_after_a_correct_query():
    h = _raw([query(IP, err=BAD_IP)], [query(IP, err=BAD_IP)], [query(ADDRESS)])["messages"]
    results = [(_tails(rows, result) if result else []) for _, rows, result in _boundaries(h)]
    assert list(map(len, results)) == [1, 1, 0]
    assert "发出 #1" in results[0][0] and "本次回包" in results[0][0]
    assert "发出 #2" in results[1][0] and "依据草稿" in results[1][0]
    assert results[1][0].count(drift_prompt._VERIFIED) == 1


def test_only_newly_confirmed_items_including_later_batches_are_sent():
    h = _raw(
        [_failure(PARTIAL), query(IP)],
        [_failure(GUARDED)],
        [_time(), columns(), selector()],
    )["messages"]
    batches = [(_tails(rows, result) if result else []) for _, rows, result in _boundaries(h)]
    assert list(map(len, batches)) == [0, 1, 3]
    assert "第 2 轮发出 #3" in batches[1][0] and "端口" in batches[1][0]
    for field in ["end_time", "字段路径", "field_selector"]:
        assert sum(field in text for text in batches[2]) == 1


def test_only_the_actual_holmes_history_append_matches_the_inspected_request():
    h = _example()["messages"]
    draft = _model({**h[1], "content": None})
    actor = DriftObserver(h[:1], **_ARGS)
    _inspect(actor, draft)
    _choose(actor, h[:1], draft, tools=_tools())
    wire = draft.model_dump(exclude_defaults=True, exclude_unset=True, exclude_none=True)
    assert wire == h[1] and "content" not in wire
    actual = [h[0], wire, *h[2:-1]]
    rebuilt = [h[0], {**wire, "content": None}, *h[2:-1]]
    assert drift_prompt.verified_batch(rebuilt, compacted=False)["actions"]
    assert _input(actor, rebuilt) is None
    assert len(_tails(actual, _input(actor, actual))) == 2


def test_no_following_model_call_for_terminal_median_check():
    messages = _rows()
    report = decision_drift.locate(messages, compacted=False)
    assert decision_drift.verified_actions(report)[-1]["kind"] == "median_conflict"
    assert list(replay._plan(report, verified=True)) == [2]
    [(_, rows, result)] = list(_boundaries(messages))
    assert len(_tails(rows, result)) == 2
    assert all("排除" in tail for tail in _tails(rows, result))
