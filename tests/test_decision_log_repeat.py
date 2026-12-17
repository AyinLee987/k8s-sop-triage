"""The later schedule is fixed before the first choice, even for deliberately changing inputs."""

import json
from collections import Counter
from copy import deepcopy
from itertools import product

import pytest
from test_cart_stream import _ARGS
from test_decision_correction import _feed
from test_log_recheck import INCLUDE, POD, _history, _row

from scripts import decision_log_repeat as lab


def _broken(message):
    first = deepcopy(message)
    fn = first["tool_calls"][0]["function"]
    fn["arguments"] = fn["arguments"].replace(json.dumps(INCLUDE), INCLUDE)
    return first


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("early", ["nonempty", "empty"])
@pytest.mark.parametrize("late", ["nonempty", "empty", "repeat_text"])
def test_guard_exposes_each_attempt_with_no_lookahead_or_extra_edits(early, late, compact):
    original = _history([_row(early)], [_row(late, compact=compact)])
    guard = lab._Observe([], adopt=True, **_ARGS)
    changed, first = _feed(guard, [], _broken(original[0]))
    assert changed and first == original[0] and guard.source == 1 and not guard.notes
    prefix = [first, original[1]]
    changed, again = _feed(guard, prefix, original[2])
    assert not changed and again == original[2] and len(guard.notes) == 1
    pending = deepcopy(guard.notes[0])
    assert pending["pending"] == [2] and not pending["last"]
    changed, _ = _feed(guard, [*prefix, again, original[3]], original[-1])
    assert not changed and guard.notes[0] == pending
    final = guard.notes[1]
    assert final["last"][0]["state"] == late and not final["pending"]
    assert guard.observed == 3 and not guard.active
    assert all(token not in repr(guard.notes) for token in (POD, INCLUDE, "tool_call_id", "private-"))


@pytest.mark.parametrize("reason", ["observe", "multiple", "already_good", "paused"])
def test_stream_only_selects_an_isolated_unsigned_first_action(reason):
    flags = {**_ARGS}
    if reason == "paused":
        flags["iteration_offset"] = 1
    guard = lab._Observe([], adopt=reason != "observe", **flags)
    clean = _history([_row(), _row()] if reason == "multiple" else [_row()])[0]
    changed, _ = _feed(guard, [], clean if reason == "already_good" else _broken(clean))
    assert not changed and guard.source is None


@pytest.mark.parametrize("omit", [False, True])
def test_control_changes_only_early_quotes(omit):
    params = {**_row()[0], "filter": "error"}
    before, late = lab._requests(params, omit, False)
    after, other = lab._requests(params, omit, True)
    assert late == other
    fn = before["tool_calls"][0]["function"]
    fn["arguments"] = fn["arguments"].replace(": error,", ': "error",')
    assert before == after and json.loads(fn["arguments"]) == params
    assert ("exclude_filter" not in json.loads(late["tool_calls"][0]["function"]["arguments"])) == omit


@pytest.mark.parametrize("adopt,blocked", [(False, False), (True, False), (True, True)])
def test_count_new_and_lost_hits_separately(adopt, blocked):
    out = Counter()
    for a, b in product((False, True), repeat=2):
        out.update(lab._measure(a, b, adopt, blocked, int(adopt) + int(not blocked)))
    assert out["cases"] == 4 and out["requests"] == 8
    assert out["reads"] == out["first_pages"] + out["late_pages"]
    assert out["first_pages"] == out["pending_alerts"] == 4 * int(adopt)
    assert out["blocked"] == 4 * int(blocked)
    assert out["missed_appearance"] == out["missed_disappearance"] == int(blocked)
    assert out["positive_late"] == out["negative_late"] == 2 * int(not blocked)


@pytest.mark.parametrize(
    "adopt,blocked,reads", [(False, True, 0), (True, True, 2), (False, False, 0), (True, False, 1)]
)
def test_conflicting_counter_and_assigned_schedule_fail_the_trial(adopt, blocked, reads):
    with pytest.raises(ValueError):
        lab._measure(False, True, adopt, blocked, reads)
