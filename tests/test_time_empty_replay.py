"""Compare only the latest replies on the wire. Use no historical transcript."""

from copy import deepcopy

import pytest
from test_decision_filters import _origin
from test_log_funnel import POD
from test_log_selection_observer import _history
from test_log_stages import page

from scripts import time_empty_replay as replay
from triage import drift_prompt


def test_an_earlier_empty_and_a_parallel_sibling_cannot_supply_the_current_counters():
    h = _history(
        _origin(0), ("no_data", page(9557, 9557, 0, filter=None, exclude_filter=None)), _origin(2), batch=2
    )
    before = deepcopy(h)
    rows = replay._empty(h, 3)
    assert len(rows) == 2 and h[1]["tool_call_id"] not in rows
    focus = rows[h[-1]["tool_call_id"]]
    assert (focus["issued"], focus["stage"], focus["outside"], focus["hint"]) == (2, "time", 9557, "pod")
    other = rows[h[-2]["tool_call_id"]]
    assert (other["issued"], other["stage"], other["outside"]) == (3, "exclude", 0)
    assert h == before


def test_same_batch_changes_remain_at_their_own_call_id_without_body_or_token_cache():
    before = _history(_origin(), _origin(), batch=2)
    before[-1]["token_count"] = 123
    after = deepcopy(before)
    after[-1].pop("token_count")
    after[-1]["content"] += "\n\n" + drift_prompt._VERIFIED + "private"
    assert replay._changed(before, after) == {before[-1]["tool_call_id"]: [drift_prompt._VERIFIED]}


@pytest.mark.parametrize("bad", ["earlier", "reorder", "replacement", "status", "token", "unknown", "over"])
def test_damage_is_not_a_note(bad):
    before = _history(_origin(), _origin(), _origin(), batch=2)
    after = deepcopy(before)
    row = after[1 if bad == "earlier" else -1]
    row.pop("token_count", None)
    row["content"] += "\n\n" + drift_prompt._VERIFIED + "private"
    if bad == "reorder":
        after[-1], after[-2] = after[-2], after[-1]
    if bad == "replacement":
        row["content"] = "changed"
    if bad == "status":
        row["status"] = "error"
    if bad == "token":
        row["token_count"] = 1
    if bad == "unknown":
        row["content"] = before[-1]["content"] + "\n\nunknown"
    if bad == "over":
        row["content"] += "测" * 343
    with pytest.raises(ValueError):
        replay._changed(before, after)


def test_followup_census_does_not_skip_a_tie_or_select_a_later_page():
    later = ("no_data", page(120, 120, 0, filter=None, exclude_filter=None, pod_name=POD))
    h = _history(_origin(0), later)
    assert replay._followups(h) == {"contradictions": 1, "first_time_empty": 1}
    tied = _history(_origin(0), later, later, batch=2)
    assert replay._followups(tied) == {"contradictions": 1, "absent_or_tied": 1}
    bad = _history(_origin(0), later, later)
    bad[3]["content"] = "no counters"
    assert replay._followups(bad) == {"contradictions": 1, "other_or_unknown": 1}
