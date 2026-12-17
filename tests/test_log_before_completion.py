"""Review completed log receipts before a new model choice can influence the notice."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_decision_correction import _feed
from test_decision_log_repeat import _broken
from test_log_correction import _actor
from test_log_recheck import INCLUDE, POD, _history, _row

from triage import log_recheck


def _ready(*later, initial="empty", reverse=False):
    history = _history([_row(initial)], *later, reverse=reverse)
    actor = _actor()
    assert actor.before_completion([], compacted=False) is None
    changed, selected = _feed(actor, [], _broken(history[0]))
    assert changed and selected == history[0]
    assert actor.before_completion(history[:2], compacted=False) is None
    for index, message in enumerate(history[2:-1], 2):
        if message["role"] == "assistant":
            changed, selected = _feed(actor, history[:index], message)
            assert not changed and selected == message
    return actor, history[:-1], history[-1]


@pytest.mark.parametrize("initial", ["empty", "nonempty"])
@pytest.mark.parametrize("style", ["repeat_text", "damaged", "nonempty", "empty"])
@pytest.mark.parametrize("compact", [True, False])
def test_only_incomplete_observation_warns_once_before_choice(initial, style, compact):
    query = _row("nonempty" if style == "damaged" else style, compact=compact)
    guard, history, answer = _ready([query], initial=initial)
    if style == "damaged":
        history[-1]["content"] = history[-1]["content"][:-30]
    before = deepcopy((history, guard.latest, guard.adopted, guard.evidence))
    hint = guard.before_completion(history, compacted=False)
    assert (history, guard.latest, guard.adopted, guard.evidence) == before
    assert guard.before_completion(history, compacted=False) is None
    assert bool(hint) == (style in ("repeat_text", "damaged"))
    if hint:
        assert hint["pending"] == [] and hint["source"] == 1
        (row,) = hint["last"]
        assert row["issued"] == 2 and row["turn"] == 2 and "shown" not in row
        assert row["state"] == ("repeat_text" if style == "repeat_text" else "unverified")
        assert "第 2 轮请求 #2" in hint["advice"][0]
        assert all(s not in repr(hint) for s in (POD, INCLUDE, "private-", "tool_call_id"))
        hint["last"].clear()
    changed, visible = _feed(guard, history, answer)
    assert not changed and visible == answer
    assert guard.latest["log_recheck"]["last"][0]["issued"] == 2
    assert guard.evidence == before[-1]
    assert guard.before_completion(history, compacted=False) is None


@pytest.mark.parametrize("reverse", [True, False])
def test_wait_for_entire_batch_then_separate_gaps_from_other_evidence(reverse):
    guard, history, _ = _ready([_row("repeat_text"), _row("empty"), _row(limit=2)], reverse=reverse)
    assert guard.before_completion(history[:-1], compacted=False) is None
    assert guard.before_completion(history[:-2], compacted=False) is None
    note = guard.before_completion(history, compacted=False)
    assert [(row["issued"], row["state"]) for row in note["last"]] == [(2, "repeat_text"), (3, "empty")]
    text = "".join(note["advice"])
    assert "第 2 轮请求 #2 缺少" in text and "第 2 轮请求 #3 有独立" in text
    assert "#4" not in text and "本轮" not in text


@pytest.mark.parametrize(
    "change", ["source", "pending", "paused", "edited", "reply_id", "compacted", "partial", "invalid"]
)
def test_do_not_advise_on_a_changed_pause_or_incomplete_prefix(change):
    guard, history, _ = _ready([_row("repeat_text")])
    if change == "source":
        guard.adopted = None
    elif change == "pending":
        guard._pending = b"pending"
    elif change == "paused":
        history[-1]["approval_token"] = "private-token"
    elif change == "edited":
        history[0]["content"] = "changed"
    elif change == "reply_id":
        history[-1]["tool_call_id"] = "other"
    elif change == "partial":
        history.pop()
    elif change == "invalid":
        history.append(SimpleNamespace())
    assert guard.before_completion(history, compacted=change == "compacted") is None


def test_old_gap_across_unrelated_turn_is_not_reissued_or_relabelled():
    guard, history, _ = _ready([_row("repeat_text")], [_row(limit=2)])
    assert guard.before_completion(history, compacted=False) is None
    assert log_recheck.completed_gap(history, source=1) is None
    planned = _history([_row()], [_row("repeat_text")], [_row(limit=2)], [_row("empty")])
    view = log_recheck.review(planned[:-2], source=1)
    assert view["pending"] == [4] and view["last"][0]["turn"] == 2
    assert "第 2 轮请求 #2" in view["advice"][0]
    assert "待发日志请求 #4" in view["advice"][1]


def test_a_new_equivalent_batch_can_supply_its_own_advisory():
    history = _history([_row()], [_row("repeat_text")], [_row("repeat_text")], [_row("nonempty")])
    guard = _actor()
    for i in (0, 2, 4, 6):
        changed, chosen = _feed(guard, history[:i], _broken(history[i]) if i == 0 else history[i])
        assert changed == (i == 0) and chosen == history[i]
        prefix = history[: i + 2]
        note = guard.before_completion(prefix, compacted=False)
        if i in (2, 4):
            assert note["last"] == [{"turn": i // 2 + 1, "issued": i // 2 + 1, "state": "repeat_text"}]
        else:
            assert note is None
        assert guard.before_completion(prefix, compacted=False) is None


def test_no_effect_when_not_adopted_and_no_preference_for_prior_page():
    guard = _actor(None)
    history = _history([_row()], [_row("repeat_text")])
    for i in (0, 2):
        _feed(guard, history[:i], history[i])
    assert guard.before_completion(history[:-1], compacted=False) is None
    pages = []
    for initial in ("empty", "nonempty"):
        guard, prefix, _ = _ready([_row("repeat_text")], initial=initial)
        pages.append(guard.before_completion(prefix, compacted=False))
    assert pages[0] and pages[0] == pages[1]
