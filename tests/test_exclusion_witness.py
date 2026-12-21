"""A denial and an observable source must have precisely matching scopes."""

import pytest
from test_cart_reply_guards import _page
from test_decision_log_scope import _decision
from test_decision_scope import _card, _scenario
from test_latency_filters import CLIENT, SERVER, selected
from test_visible_failures import CODE

from triage import decision_log_scope as scope


def _notes(*pages, why="日志无 500"):
    return _decision(*_scenario(True, *pages), why=why)


@pytest.mark.parametrize("index", [0, 1])
def test_explicit_other_app_cannot_supply_a_counterexample(index):
    rows = list(_card())
    rows[index]["app"] = "other"
    assert not _notes(_page(*rows))


@pytest.mark.parametrize(
    "include,exclude,usable",
    [
        ("request", "health", True),
        ("request.*", "health", True),
        (".*request", "health", True),
        (".*", "health", False),
        ("request.*abc.*", "health", False),
        ("request.*|", "health", False),
        ("request.*error|request.*complete", "health", True),
        ("missing.*request", "health", False),
        ("request error|" + SERVER, "health", True),
        ("request error|" + CLIENT, "health", False),
        ("missing", "health", False),
        ("request", "complete", False),
        ("request", "error", False),
    ],
)
def test_evidence_must_fit_the_original_selection(include, exclude, usable):
    assert bool(_notes(selected(_card(), include, exclude))) is usable


def test_disqualified_page_can_veto_but_never_substitute_for_the_first_valid_page():
    rows = _card()
    bad = selected(rows, "missing")
    good = _page(*rows)
    (note,) = _notes(bad, good)
    assert note["pages"][0]["issued"] == 2
    veto = selected([{**rows[1], CODE: 200}], "missing")
    assert not _notes(good, veto)
    assert not _notes(veto, good)


@pytest.mark.parametrize("status", [499, 500, 503, 599])
@pytest.mark.parametrize("paired", [False, True])
@pytest.mark.parametrize("why", ["日志无 500", "日志无 5xx", "日志无错误", "日志无错误、无 500"])
def test_match_only_the_supported_observation(why, status, paired):
    error, done = _card()
    done[CODE] = status
    notes = _notes(_page(*([error, done] if paired else [done])), why=why)
    http = status >= 500
    exact = status == 500
    pair = http and paired
    expected = {
        "日志无 500": "http_500" if exact else None,
        "日志无 5xx": "http_5xx" if http else None,
        "日志无错误": "paired_errors" if pair else None,
        "日志无错误、无 500": (
            "errors_and_http_500"
            if pair and exact
            else "http_500"
            if exact
            else "paired_errors"
            if pair
            else None
        ),
    }[why]
    if expected is None:
        assert notes == []
        return
    (note,) = notes
    assert note["measure"] == expected and note["kind"] == ("visible_pair" if paired else "visible_status")
    span = why[slice(*note["span"])]
    if "、" in why and expected != "errors_and_http_500":
        assert span == ("日志无错误" if pair else "无 500")
        assert "clauses" not in note
    else:
        assert span == why
    detail = scope.describe(note)
    assert f"第 {2 if paired else 1} 行返回 {status}" in detail
    assert ("第 1 行报错" in detail) == paired
    if not exact:
        assert "返回 500" not in detail
    assert "private" not in detail


def test_first_visible_counterexamples_can_be_on_different_pages():
    e, d = _card("earlier")
    a, b = _card("later")
    earlier = _page(e, {**d, CODE: 503})
    later = _page(a, b)
    text = "CPU 正常，日志无错误、无 500"
    both = _notes(earlier, later, why=text)
    assert [n["measure"] for n in both] == ["paired_errors", "http_500"]
    assert [text[slice(*n["span"])] for n in both] == ["日志无错误", "无 500"]
    assert [n["pages"][0]["issued"] for n in both] == [1, 2]
    assert len(_notes(later, earlier, why=text)) == 1
    (first,) = _notes(_page(d), later, why="日志无5xx")
    assert first["kind"] == "visible_status" and first["pages"][0]["issued"] == 1


def test_earliest_completion_not_dict_order_when_two_requests_interleave():
    e, d = _card("starts-first")
    _, early = _card("ends-first")
    p = _page(e, {**early, CODE: 503}, d)
    (wide,) = _notes(p, why="日志无5xx")
    (exact,) = _notes(p, why="日志无 500")
    assert wide["pages"][0]["completion_line"] == 2
    assert "返回 503" in scope.describe(wide)
    assert exact["pages"][0]["completion_line"] == 3
    assert "返回 500" in scope.describe(exact)


def test_single_completion_must_also_pass_selection_and_source():
    _, done = _card()
    assert not _notes(_page({**done, "app": "other"}))
    assert not _notes(selected([done], CLIENT))
    assert _notes(selected([done], SERVER))[0]["kind"] == "visible_status"


def test_no_future_page_can_move_the_first_visible_witness_earlier():
    e, d = _card()
    before = _page("ordinary line")
    late = _page(e, {**d, CODE: 503})
    assert not _notes(before, why="日志无 5xx")
    (note,) = _notes(before, late, why="日志无 5xx")
    assert note["turn"] == 3 and note["pages"][0]["visible_from"] == 3
    assert note["status"] == 503


def test_replaying_one_request_on_two_pages_does_not_make_an_error_pair():
    e, d = _card()
    pages = _page(e), _page(d)
    assert not _notes(*pages, why="日志无错误")
    (only,) = _notes(*pages, why="日志无错误、无 500")
    assert only["kind"] == "visible_status" and only["pages"][0]["issued"] == 2
    assert "行报错" not in scope.describe(only)


def test_earlier_status_and_later_pair_do_not_collapse_to_late_evidence():
    e, d = _card()
    error, status = _notes(_page(d), _page(e, d), why="日志无错误、无 500")
    assert error["measure"] == "paired_errors" and status["measure"] == "http_500"
    assert error["pages"][0]["issued"] == 2 and status["pages"][0]["issued"] == 1
