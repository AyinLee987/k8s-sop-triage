"""The edit is frozen at dispatch. The next read may concern an entirely different snapshot."""

import json
from copy import deepcopy

import pytest
from test_drift_suggestion_links import _history
from test_drift_suggestions import _hinted
from test_log_stages import page, record

from scripts import drift_immediate_edits as edits
from triage import log_suggestions


def test_when_the_read_changes_the_edit_stays_the_same():
    good, archive = _history()
    before = deepcopy((good, archive))
    first = edits.audit(good, archive)
    assert (good, archive) == before
    second = edits.audit(*_history(positive_page=False))
    assert first["read_nonempty"] == first["omitted"] == second["read_empty"] == 1
    assert not second["omitted"]
    for c in (first, second):
        assert c["pairs"] == c["immediate"] == c["pages_with_immediate"] == 1
        assert c["only_cap"] == c["window_moving"] == c["next_filter_only"] == 1
        assert not any(s in json.dumps(c) for s in ("frontend", "private"))


def test_absent_hint_or_two_fields_changed():
    assert not edits.audit(*_history(hint=False))["immediate"]
    counts = edits.audit(*_history(positive_page=False, limit=40))
    assert counts["next_filter_also_changed"] == 1 and not counts["only"]


def test_two_parallel_sources_never_choose_a_convenient_one():
    source = _hinted(total=7, matched=0)
    h = record(source, source, page(7, 7, filter=None, exclude_filter=None))["messages"]
    h[0]["tool_calls"] += h.pop(2)["tool_calls"]
    assert not edits._immediate(h[:4])
    assert not edits._immediate([h[0], h[2], h[1], h[3]])


def test_two_edits_same_page_are_independent():
    source = _hinted(total=7, matched=0)
    follow = page(7, 7, filter=None, exclude_filter=None)
    h = record(source, follow, follow)["messages"]
    h[2]["tool_calls"] += h.pop(4)["tool_calls"]
    assert edits._immediate(h[:3]) == {
        (1, 2): ("only", "moving", "uncertain"),
        (1, 3): ("only", "moving", "uncertain"),
    }


def test_waiting_a_batch_and_removing_time_are_different():
    source = _hinted(3, 3, filter=None)
    other = page(2, 0, pod_name="frontend-something")
    follow = page(0, 0, filter=None, exclude_filter=None, start_time=None)
    h = record(source, other, follow)["messages"]
    assert not edits._immediate(h[:5])
    assert edits._immediate([h[0], h[1], h[4]]) == {(1, 2): ("only", "unbounded", "all")}


@pytest.mark.parametrize(
    "matched,limit,expected", [(3, 1, "both"), (3, 4, "filters"), (0, 1, "cap"), (0, 4, "uncertain")]
)
def test_filter_and_cap_are_not_mutually_exclusive(matched, limit, expected):
    note = log_suggestions.assess(*_hinted(3, matched, limit=limit))
    assert edits._constraint(note) == expected
