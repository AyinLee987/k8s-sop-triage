"""A cited value may exist and still not answer the requested question."""

import json
from copy import deepcopy

import pytest
from test_drift_log_citations import _pair
from test_drift_verified_prompt import _boundaries
from test_route_counts import END, POD, START, success

from scripts.drift_log_column_replay import contract
from triage import decision_log_citations
from triage import decision_log_columns as review

_HEADER = "| Pod | 完成 | 三位数 |\r\n|---|---:|---:|\r\n"
_VALUES = f"| {POD} | 1,745（#1） | 101 (#2) |"
_DRAFT = _HEADER + _VALUES


def _sources():
    return _pair(
        success(matched=1915, available=1745, total=2000),
        success(three=True, matched=101, available=85, total=2000),
    )


def _ticket():
    return {**contract(), "start_time": START, "end_time": END}


def _check(draft=_DRAFT, ticket=None, rows=None):
    return review.review(_sources() if rows is None else rows, draft, _ticket() if ticket is None else ticket)


def _checks(draft=_DRAFT, ticket=None, rows=None):
    return [c["check"] for c in _check(draft, ticket, rows)["cells"]]


def test_detect_only_one_wrong_stage_on_the_right_query_and_citation():
    h = _sources()
    result = _check()
    assert result == _check(rows=[h[0], h[2], h[1]])
    assert result["through_turn"] == 1 and result["state"] == "checked" and not result["unverified_rows"]
    assert _checks() == ["as_requested", "other_stage"]
    a, b = result["cells"]
    assert (b["line"], b["column"], b["issued"], b["requested"]) == (3, 3, 2, "available")
    assert _DRAFT[slice(*b["citation_span"])] == "#2"
    assert _DRAFT[slice(*b["number_span"])] == "101" and b["available"] == 85
    assert _DRAFT[slice(*a["number_span"])] == "1,745"
    assert all(x not in json.dumps(result) for x in ("private", START, END, "took_ms", "/cart", POD))
    assert _checks(_DRAFT.replace("101", "85")) == ["as_requested"] * 2


def test_count_semantics_come_from_ticket_not_from_a_guessed_header_or_later_prose():
    ticket = _ticket()
    ticket["columns"][1]["stage"] = "matched"
    assert _checks(ticket=ticket) == ["as_requested"] * 2
    assert _checks(_DRAFT.replace("101", "85"), ticket) == ["as_requested", "other_stage"]
    named = _DRAFT.replace("三位数", "100–999 毫秒候选数（Matched）")
    assert _checks(named) == _checks()
    assert _check(named + "\n\n另附一条说明") == _check(named)
    odd = _check(_DRAFT.replace("101", "689123"))
    assert odd["cells"][1]["check"] == "other_value" and "689123" not in str(odd)


def test_same_stage_or_identical_counts_do_not_hide_swapped_queries():
    d = _HEADER + f"| {POD} | 85 (#2) | 1,745 (#1) |"
    assert all(c["stage"] == "available" for c in decision_log_citations.review(_sources(), d)["cells"])
    assert _checks(d) == ["different_filter"] * 2
    equal = _pair(success(matched=101, available=85), success(three=True, matched=101, available=85))
    assert _checks(d.replace("1,745", "85"), rows=equal) == ["different_filter"] * 2
    t = _ticket()
    t["columns"][0]["filter"] = "(unused)"
    assert _checks(ticket=t) == ["different_filter", "other_stage"]


@pytest.mark.parametrize(
    "bad",
    [
        "columns",
        "extra",
        "aliases",
        "shared",
        "label",
        "stage",
        "type",
        "whitespace",
        "filter",
        "number",
        "order",
        "repeat",
    ],
)
def test_ambiguous_or_unrecognized_contract_abstains(bad):
    t = _ticket()
    a, b = t["columns"]
    if bad == "columns":
        t["columns"].pop()
    elif bad == "extra":
        t["unknown"] = True
    elif bad == "aliases":
        a["headers"] = "完成"
    elif bad == "shared":
        b["headers"].append("完成")
    elif bad == "label":
        a["headers"] = ["新列"]
    elif bad == "stage":
        b["stage"] = "total"
    elif bad == "type":
        b["stage"] = True
    elif bad == "whitespace":
        a["headers"].append(" surprise ")
    elif bad == "filter":
        del b["filter"]
    elif bad == "number":
        b["filter"] = 34
    elif bad == "order":
        t["columns"].reverse()
    else:
        b["headers"].append("三位数")
    result = _check(ticket=t)
    assert result == {"through_turn": 1, "state": "not_checked", "reason": "contract"}


def test_partial_rows_and_unknown_sources_are_not_clean_passes():
    rows = _sources()
    for key, val in (("namespace", "else"), ("start_time", END), ("end_time", START)):
        assert _check(ticket={**_ticket(), key: val})["reason"] == "rows"
    assert _check("正文\n" + _DRAFT)["reason"] == "format"
    assert _check(_DRAFT.replace("三位数", "命中"))["reason"] == "contract"
    for text in (_DRAFT.replace(POD, "other"), _DRAFT.replace("#2", "#3")):
        assert _check(text)["unverified_rows"] == [3]
    other = _VALUES.replace("#1", "#3").replace("#2", "#4")
    dup = _check(_DRAFT + "\r\n" + other)
    assert dup["state"] == "not_checked" and dup["unverified_rows"] == [3, 4]
    partial = _check(_DRAFT + "\n" + other.replace(POD, "other"))
    assert partial["cells"] == _check()["cells"] and partial["unverified_rows"] == [4]
    rows[1]["content"] = rows[1]["content"][:-73]
    assert _check(rows=rows)["state"] == "not_checked"
    equal = _pair(success(), success(three=True, matched=85, available=85))
    assert _check(rows=equal)["state"] == "not_checked"


def test_live_read_is_bound_to_observed_receipts_and_does_not_change_tool_findings():
    h = [{"role": "user", "content": "draft"}, *_sources(), {"role": "assistant", "content": "done"}]
    for req in h[1]["tool_calls"]:
        req["type"] = "function"
    actor, rows, _ = next(_boundaries(h))
    ticket = _ticket()
    saved = deepcopy((rows, ticket, actor.first_verified))

    def check(history, compacted=False):
        return actor.log_column_checks(history, compacted=compacted, draft=_DRAFT, contract=ticket)

    assert check(rows) == _check()
    assert saved == (rows, ticket, actor.first_verified)
    assert check(rows, True) is check(rows[:-1]) is None
    swapped = [*rows[:2], *reversed(rows[2:])]
    assert check(swapped) is None
    assert check(rows) == _check()
