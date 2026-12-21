"""Only replace a page within one verified rejection, never a distinct candidate."""

from copy import deepcopy
from itertools import permutations

import pytest
from test_cart_reply_guards import _page
from test_failure_timing import card
from test_incident_latency import _CARD, check, parts, sample
from test_latency_filters import selected
from test_visible_failures import CODE, REQ

from triage import claim_focus, decision_review, frontend_failures, incident_scope


def _rows():
    rows = card()
    rows[0].update(error=_CARD, severity="error")
    return rows


def _copies(mode):
    rows = _rows()
    invalid = selected(rows, "visa_electron")
    good = _page(*rows)
    return {
        "retry": (invalid, good, 2),
        "already": (good, invalid, 1),
        "both": (good, selected(rows, "request"), 1),
        "neither": (invalid, selected(rows, "request", exclude="error"), None),
    }[mode]


def _reorder(raw, parallel, reply_order, archive_order):
    if parallel:
        user, first, a, second, b, third, c, answer = raw["messages"]
        first["tool_calls"].extend(second["tool_calls"] + third["tool_calls"])
        replies = [a, b, c]
        raw["messages"] = [user, first, *[replies[i] for i in reply_order], answer]
    archive = raw["tool_calls"]
    raw["tool_calls"] = [archive[i] for i in archive_order]
    return raw


def _answer(raw):
    h = raw["messages"]
    check_now = decision_review.review(h).get("symptom_check")
    return check_now["source"]["issued"] if check_now else None


@pytest.mark.parametrize("mode", ["retry", "already", "both", "neither"])
@pytest.mark.parametrize("parallel,reply_order", [(False, (0, 1, 2)), (True, (1, 0, 2)), (True, (2, 0, 1))])
@pytest.mark.parametrize("archive_order", list(permutations(range(3))))
def test_only_the_eligible_copy_can_supply_all_three_coordinates(mode, parallel, reply_order, archive_order):
    first, second, want = _copies(mode)
    raw = _reorder(sample(True, first=first, other=[second]), parallel, reply_order, archive_order)
    before = deepcopy(raw)
    history = raw["messages"][:-1]
    live = incident_scope.review(history)
    assert (live["source"]["issued"] if live else None) == want
    assert _answer(raw) == want
    note, _ = check(raw)
    assert (claim_focus.project(raw)["state"] == "separated") is (want is not None)
    if not want:
        assert note is None
    else:
        assert (note["issued"], note["returned"], note["archive"]) == (
            want,
            reply_order.index(want - 1) + 1,
            archive_order.index(want - 1) + 1,
        )
        assert note["visible_from"] == (2 if parallel else want + 1)
        assert (note["error_line"], note["completion_lines"]) == (1, [2])
    assert raw == before


@pytest.mark.parametrize("change", ["other", "split", "conflict", "reversed", "type", "changed", "level"])
@pytest.mark.parametrize("reorder", [False, True])
@pytest.mark.parametrize("parallel", [False, True])
def test_a_different_or_incomplete_copy_does_not_rescue_an_invalid_first_page(change, reorder, parallel):
    original = _rows()
    rows = deepcopy(original)
    if change == "other":
        for r in rows:
            r[REQ] = "other-request"
    if change == "conflict":
        rows[-1][CODE] = 200
    if change == "type":
        rows[-1]["http.resp.took_ms"] = 290.0
    if change == "changed":
        rows[0]["new_field"] = "different"
    if change == "level":
        rows[0].pop("severity")
    if change == "reversed":
        rows.reverse()
    rest = [_page(*rows)] if change != "split" else [_page(rows[0]), _page(rows[1])]
    raw = sample(True, first=selected(original, "visa_electron"), other=rest)
    if parallel:
        user, *pairs, answer = raw["messages"]
        first = pairs[0]
        for command in pairs[2::2]:
            first["tool_calls"].extend(command["tool_calls"])
        raw["messages"] = [user, first, *reversed(pairs[1::2]), answer]
    if reorder:
        raw["tool_calls"].reverse()
    assert _answer(raw) is None
    assert claim_focus.project(raw)["state"] == "unchanged"
    assert not check(raw)[0]
    if change == "other":
        trace, _ = parts(raw)
        assert len(frontend_failures.evidence(raw, trace["events"])) == 2


def test_future_receipt_cannot_rewrite_an_earlier_source():
    bad, good, _ = _copies("retry")
    raw = sample(True, first=bad, other=[good])
    trace, _ = parts(raw)
    earlier = [e for e in trace["events"] if e["visible_from"] <= 2]
    assert frontend_failures.evidence(raw, earlier)[0]["call"] == 1
    assert frontend_failures.evidence(raw, trace["events"])[0]["call"] == 2


def test_changed_error_metadata_is_not_a_repeated_refusal():
    first = _rows()
    second = deepcopy(first)
    second[0]["severity"] = "ERROR"
    raw = sample(True, first=_page(*first), other=[_page(*second)])
    assert _answer(raw) is None
    assert claim_focus.project(raw)["state"] == "unchanged"


def test_competing_third_request_is_not_silently_eliminated():
    bad, good, _ = _copies("retry")
    other = [{**row, REQ: "another-request"} for row in _rows()]
    raw = sample(True, first=bad, other=[good, selected(other, "visa_electron")])
    assert _answer(raw) is None
    assert claim_focus.project(raw)["state"] == "unchanged"
    assert not check(raw)[0]
