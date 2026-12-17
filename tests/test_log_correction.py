"""A trusted host can select one isolated log quote repair, independently of field edits."""

from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_correction import _feed
from test_decision_log_repeat import _broken
from test_endpoint_dispatch import SECOND, _bad
from test_endpoint_query import query
from test_log_recheck import INCLUDE, POD, _history, _row
from test_tool_localization_query import _raw

from triage.log_correction import LogCorrection


def _actor(policy="quote_log", **changes):
    return LogCorrection([], policy=policy, **{**_ARGS, **changes})


@pytest.mark.parametrize("policy", [None, True, "observe", "all", "fields", "caller", [], {}, "quote_log"])
def test_one_policy_and_no_mutation(policy):
    row = _history([_row()])[0]
    original = _broken(row)
    saved = deepcopy(original)
    guard = _actor(policy)
    changed, selected = _feed(guard, [], original)
    assert original == saved
    assert changed == (policy == "quote_log")
    assert selected == (row if changed else original)
    if changed:
        assert guard.adopted == {
            "turn": 1,
            "issued": 1,
            "position": 1,
            "kind": "quote_log",
            "receipt": "awaiting",
        }
    else:
        assert guard.adopted is guard.evidence is None


@pytest.mark.parametrize("style", ["nonempty", "empty", "repeat_text", "error"])
@pytest.mark.parametrize("again", ["empty", "nonempty", "repeat_text"])
def test_noninitial_turn_with_prior_batch_and_independent_latest_attempt(style, again):
    page = "nonempty" if style == "error" else style
    history = _history([_row(limit=2), _row(limit=3)], [_row(page)], [_row(again, compact=True)], reverse=True)
    if style == "error":
        history[4]["status"] = "error"
    guard = _actor()
    changed, _ = _feed(guard, [], history[0])
    assert not changed
    changed, chosen = _feed(guard, history[:3], _broken(history[3]))
    assert changed and chosen == history[3]
    assert guard.adopted["turn"] == 2 and guard.adopted["issued"] == 3
    changed, later = _feed(guard, history[:5], history[5])
    assert not changed and later == history[5]
    assert guard.latest["log_recheck"]["pending"] == [4]
    original = deepcopy(guard.evidence)
    assert guard.adopted["receipt"] == ("unverified" if style == "error" else style)
    if style in ("empty", "nonempty"):
        assert original == {"state": style, "shown": int(style == "nonempty"), "multiple_containers": False}
    else:
        assert original is None
    changed, _ = _feed(guard, history[:-1], history[-1])
    assert not changed and guard.evidence == original
    note = guard.latest["log_recheck"]
    assert note["source"] == 3 and note["last"][0]["state"] == again
    assert not any(s in repr(vars(guard)) for s in (POD, INCLUDE, "private-", "tool_call_id"))


@pytest.mark.parametrize("compact", [True, False])
@pytest.mark.parametrize("style", ["nonempty", "empty", "repeat_text"])
def test_already_issued_even_when_a_read_failed(compact, style):
    history = _history([_row(style, compact=compact)], [_row()])
    guard = _actor()
    _feed(guard, [], history[0])
    changed, _ = _feed(guard, history[:2], _broken(history[2]))
    assert not changed and guard.adopted is None
    assert guard.latest["notices"][0]["reason"] == "already_issued"


@pytest.mark.parametrize(
    "option",
    [{"iteration_offset": 1}, {"tool_number_offset": 1}, {"frontend_tool_results": []}, {"tool_decisions": []}],
)
def test_resumption_and_preexisting_decisions_do_not_authorize_a_change(option):
    changed, _ = _feed(_actor(**option), [], _broken(_history([_row()])[0]))
    assert not changed


def test_a_second_independent_quote_edit_is_not_selected():
    history = _history([_row()], [_row(limit=2)])
    guard = _actor()
    changed, _ = _feed(guard, [], _broken(history[0]))
    assert changed
    changed, _ = _feed(guard, history[:2], _broken(history[2]))
    assert not changed and guard.adopted["issued"] == 1
    assert guard.latest["candidate"]["kind"] == "quote_log" and "log_recheck" not in guard.latest


def test_original_echo_or_changed_history_cannot_certify_an_adopted_request():
    history = _history([_row()])
    guard = _actor()
    changed, _ = _feed(guard, [], _broken(history[0]))
    assert changed
    changed, _ = _feed(guard, [_broken(history[0]), history[1]], history[-1])
    assert not changed and not guard.active and guard.latest is guard.evidence is None
    assert guard.adopted["receipt"] == "awaiting"


def test_field_edits_are_not_in_scope():
    history = _raw([_bad()], [query(SECOND)])["messages"][:-2]
    start = next(i for i, m in enumerate(history) if m["role"] == "assistant")
    guard = LogCorrection(history[:start], policy="quote_log", **_ARGS)
    _feed(guard, history[:start], history[start])
    changed, _ = _feed(guard, history[:-1], history[-1])
    assert not changed and guard.latest["candidate"]["kind"] == "address_field"


@pytest.mark.parametrize("position", [1, 2])
@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("policy", ["quote_log", "quote_log_batch", None])
def test_one_quoted_field_in_a_batch_needs_its_own_opt_in(position, reverse, policy):
    rows = [_row("empty", limit=2)]
    rows.insert(position - 1, _row())
    history = _history(rows, [_row("repeat_text")], reverse=reverse)
    original = deepcopy(history[0])
    original["tool_calls"][position - 1] = _broken({"tool_calls": [original["tool_calls"][position - 1]]})[
        "tool_calls"
    ][0]
    saved = deepcopy(original)
    guard = _actor(policy)
    changed, selected = _feed(guard, [], original)
    assert saved == original and changed == (policy == "quote_log_batch")
    assert selected == (history[0] if changed else original)
    if not changed:
        assert guard.adopted is None
        return
    assert guard.adopted["issued"] == guard.position == position
    _feed(guard, history[:3], history[3])
    assert guard.adopted["receipt"] == "nonempty" and guard.evidence["shown"] == 1
    assert guard.latest["log_recheck"]["pending"] == [3]
    _feed(guard, history[:-1], history[-1])
    assert guard.latest["log_recheck"]["last"] == [{"issued": 3, "turn": 2, "state": "repeat_text"}]


@pytest.mark.parametrize("mode", ["other_invalid", "other_quote", "same", "empty", "same_compact"])
def test_batch_edit_refuses_collisions_or_broken_peers(mode):
    other = _row(limit=2)
    if mode in ("same", "same_compact"):
        other = _row(compact=mode == "same_compact")
    message = _broken(_history([_row(), other])[0])
    peer = message["tool_calls"][1]
    if mode == "other_invalid":
        peer["function"]["arguments"] = '{"broken":'
    if mode == "other_quote":
        message["tool_calls"][1] = _broken({"tool_calls": [peer]})["tool_calls"][0]
    if mode == "empty":
        peer["function"]["arguments"] = "[]"
    actor = _actor("quote_log_batch")
    changed, selected = _feed(actor, [], message)
    assert not changed and selected == message and actor.adopted is None
