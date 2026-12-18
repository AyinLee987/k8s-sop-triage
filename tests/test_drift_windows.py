"""Conditions detected at dispatch must not depend on replies or on array order."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_log_stages import POD, TERM, page, record

from scripts import drift_windows as audit
from triage import decision_windows


def _history(a=500, b=830, *, retry=True):
    def make(start, end):
        def at(ms):
            return f"2025-12-31T23:59:58.{ms:03}Z"

        return page(start_time=at(start), end_time=at(end), exclude_filter=None)

    inputs = [make(a, b)]
    if retry:
        inputs.append(make(400, 950))
    raw = record(*inputs)
    for call, (_, body) in zip(raw["tool_calls"], inputs, strict=True):
        call["result"]["data"] = body
    return raw["messages"], list(reversed(raw["tool_calls"]))


def test_two_checks_and_one_strict_but_ineffective_expansion():
    h, archive = _history()
    saved = deepcopy([h, archive])
    c, rows = audit.audit(h, archive)
    assert c["disjoint"] == c["time_empty"] == c["baseline_same_second"] == 2
    assert c["strict_expansion"] == c["no_effect"] == 1
    first, second = rows["same_second"]
    assert first["turn"] == first["issued"] == second["archive"] == 1
    assert first["archive"] == first["old_visible"] == second["turn"] == second["issued"] == 2
    assert second["reply"] == {"visible_from": 3, "kind": "empty", "stage": "time", "after_text": 43}
    (retry,) = rows["expansions"]
    assert retry["prior"] == retry["archive"] == 1
    assert retry["prior_archive"] == retry["issued"] == 2
    assert retry["upstream"] == "unchanged"
    assert [h, archive] == saved
    assert not any(x in json.dumps(rows) for x in [TERM, POD, "2025", "private"])


def test_same_second_touches_zero_and_should_not_be_flagged():
    h, archive = _history(0, 830, retry=False)
    c, rows = audit.audit(h, archive)
    assert c["baseline_same_second"] == 1 and c["disjoint"] == 0
    assert not rows["same_second"][0]["disjoint"]


def test_alternate_receipt_cannot_change_an_earlier_result():
    h, archive = _history()
    original = audit._drafts(h[:1], None)[2]
    archive[1]["result"]["data"] = "private"
    with pytest.raises(ValueError):
        audit.audit(h, archive)
    h[1]["content"] = "unverified"
    assert audit._drafts(h, None)[2][1] == original[1]
    assert "reply" not in original[1]


def test_parallel_drafts_remain_separate_and_do_not_become_a_retry():
    h, archive = _history()
    h[0]["tool_calls"] += h.pop(2)["tool_calls"]
    h[1], h[2] = h[2], h[1]
    c, rows = audit.audit(h, archive)
    assert c["comparisons"] == 0 and not rows["expansions"]
    assert [(e["turn"], e["issued"], e["archive"]) for e in rows["same_second"]] == [(1, 1, 2), (1, 2, 1)]


def test_request_ambiguity_and_omitted_fields():
    h, _ = _history()
    req = h[0]["tool_calls"][0]
    drafts = [(2, req)]
    good = list(decision_windows.checks(1, drafts))
    assert len(good) == 1
    fn = req["function"]
    params = json.loads(fn["arguments"])
    del params["limit"], params["exclude_filter"]
    fn["arguments"] = json.dumps(params)
    assert list(decision_windows.checks(1, drafts)) == good
    req["params"] = params
    assert not list(decision_windows.checks(1, drafts))
    del req["params"]
    fn["arguments"] = fn["arguments"][:-1] + ', "filter":"x"}'
    assert not list(decision_windows.checks(1, drafts))
