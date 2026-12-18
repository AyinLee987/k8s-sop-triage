"""Changing the next decision cannot change what the prior footer actually said."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_log_funnel import POD
from test_log_funnel import page as positive
from test_log_stages import BAR, TERM, page, record

from scripts import drift_suggestions as audit
from triage import log_stages


def _history(*, hint=True, positive_page=True, **edits):
    p, text = page(total=12, matched=0, exclude_filter=None, pod_name=POD)
    if hint:
        text = text[: -len(BAR)] + "\n".join([*log_stages._hints(p, 12), BAR])
    later = (
        positive(total=35, matched=35, excluded=0, available=17, limit=10, include=None, exclude=None)
        if positive_page
        else page(total=18, pod_name=POD, filter=None, exclude_filter=None, **edits)
    )
    raw = record((p, text), later)
    for call, body in zip(raw["tool_calls"], (text, later[1]), strict=True):
        call["result"]["data"] = body
    if positive_page:
        raw["tool_calls"][1]["result"]["status"] = "success"
    return raw["messages"], list(reversed(raw["tool_calls"]))


def test_alignment_visibility_and_original_denominator():
    h, a = _history()
    original = deepcopy((h, a))
    c, notes = audit.audit(h, a)
    assert (h, a) == original
    assert c["verified_empty"] == c["filter_edit_only"] == c["pages_with_followup"] == 1
    (note,) = notes
    (follow,) = note["later"]
    assert note["issued"] == follow["archive"] == 1
    assert note["archive"] == follow["issued"] == note["visible_from"] == follow["turn"] == 2
    assert follow["match"] == "only" and follow["clock"] == "moving"
    assert follow["actual"]["shown"] == 10 and follow["actual"]["available"] == 17
    assert note["total"] == 12 and follow["actual"]["total"] == 35
    assert note["clear_include"]["shown"] == [0, 10]
    assert not any(s in json.dumps(notes) for s in (POD, TERM, "private"))


def test_same_result_without_suggestions_does_not_count_as_an_exposure():
    c, rows = audit.audit(*_history(hint=False))
    assert not rows and c["comparisons"] == c["no_verified_suggestion"] == 1
    assert not c["filter_edit_only"]


def test_second_receipt_does_not_decide_first_action():
    h, a = _history()
    before = audit.audit(h, a)[1][0]
    h, a = _history(positive_page=False)
    after = audit.audit(h, a)[1][0]
    assert after["later"][0]["actual"]["state"] == "empty"
    for note in (before, after):
        note["later"][0].pop("actual")
    assert before == after
    h, a = _history(positive_page=False, limit=25)
    c, rows = audit.audit(h, a)
    assert c["filter_edit_also_changed"] == 1 and not c["filter_edit_only"]
    assert rows[0]["later"][0]["match"] == "also_changed"


def test_same_batch_reversal_never_reads_a_later_query_as_a_retry():
    h, a = _history()
    h[0]["tool_calls"] += h.pop(2)["tool_calls"]
    h[1], h[2] = h[2], h[1]
    c, rows = audit.audit(h, a)
    assert c["verified_empty"] == 1 and not c["comparisons"] and not rows[0]["later"]


def test_time_removal_and_literal_null_are_not_equivalent():
    p = {"start_time": "-60", "end_time": None}
    assert audit._match("time", p, dict.fromkeys(p), ["start_time"]) == "only"
    assert audit._match("time", p, dict.fromkeys(p), ["start_time", "limit"]) == "also_changed"
    assert audit._match("time", p, {**p, "start_time": "-300"}, ["start_time"]) == "other"
    for v in ("null", "other"):
        assert audit._match("filter", {}, {"filter": v}, ["filter"]) == "other"


def test_different_archive_identity_never_confirms_the_hint():
    h, a = _history()
    a[0]["tool_call_id"] = a[1]["tool_call_id"]
    with pytest.raises(ValueError):
        audit.audit(h, a)
