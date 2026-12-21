"""Limit a log check to the current exclusion field and earlier displayed rows."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page
from test_decision_scope import _card, _scenario
from test_log_funnel import POD
from test_log_funnel import page as filtered
from test_visible_failures import CODE, REQ

from triage import decision_log_scope as scope


def _decision(h, r, why="日志无错误", obj="frontend"):
    r = {**r, "not_causes": [{"object": "paymentservice", "why": "CPU 正常"}, {"object": obj, "why": why}]}
    pending = {"role": "assistant", "content": json.dumps(r, ensure_ascii=False)}
    original = deepcopy((h, pending))
    found = scope.review(h, pending)
    assert original == (h, pending)
    for note in found:
        a, b = note["span"]
        assert why[a:b] and note["field"] == "not_causes.1.why"
        assert note["service"] == "frontend"
    assert not any(
        word in json.dumps(found, ensure_ascii=False)
        for word in (POD, "private", REQ, "visa_electron", "tool_call_id", why)
    )
    return found


def test_verified_pair_is_separate_from_an_incomplete_display():
    part, witness = _decision(*_scenario(True), why="CPU 正常，日志无错误", obj=POD)
    assert part["turn"] == witness["turn"] == 2 and part["span"] == witness["span"] == [7, 12]
    assert part["kind"] == "partial_display" and witness["kind"] == "visible_pair"
    assert part["pages"] == [
        {"issued": 1, "turn": 1, "visible_from": 2, "shown": 2, "available": 5, "multiple_containers": False}
    ]
    assert witness["measure"] == "paired_errors"
    assert witness["pages"] == [
        {"issued": 1, "turn": 1, "visible_from": 2, "error_line": 1, "completion_line": 2}
    ]


@pytest.mark.parametrize(
    "why",
    [
        "只在本次显示的两行日志中未见错误",
        "日志有错误",
        "如果日志无错误，可以排除 CPU",
        "上一班说日志无错误",
        "日志无错误。之前的结论已撤回。",
        "Pod 重启前，日志无错误",
        "日志无错误？",
        "他说“日志无错误”",
        "无错误日志，但仅抽样",
        "CPU 正常，日志无错误，仍待确认",
        "日志展示不全，未展示的行中是否有报错仍待核实",
    ],
)
def test_qualified_or_indirect_claims_are_not_located(why):
    assert _decision(*_scenario(True), why=why) == []


@pytest.mark.parametrize(
    "target", ["frontend-neighbor", "frontend / paymentservice", "other/frontend", "cartservice"]
)
def test_target_must_agree(target):
    assert not _decision(*_scenario(True), obj=target)


@pytest.mark.parametrize(
    "change", ["reverse", "split", "503", "request", "conflict", "earlier_conflict", "alone"]
)
def test_no_witness_from_conflicting_or_partial_pairs(change):
    e, d = _card()
    good = _page(e, d)
    other = _page({**d, CODE: 200})
    pages = {
        "reverse": [_page(d, e)],
        "split": [_page(e), _page(d)],
        "503": [_page(e, {**d, CODE: 503})],
        "request": [_page({**e, REQ: "private-other"}, d)],
        "conflict": [good, other],
        "earlier_conflict": [other, good],
        "alone": [_page(d)],
    }
    scenario = _scenario(True, *pages[change])
    if change != "503":
        assert not _decision(*scenario, why="日志无错误")
    hits = _decision(*scenario, why="日志无 500")
    if change in ("reverse", "split", "request", "alone"):
        # An isolated completion may refute the precise status denial.
        # Do not assert that we also saw a matching error in order.
        assert [h["kind"] for h in hits] == ["visible_status"]
        assert "error_line" not in hits[0]["pages"][0]
    else:
        assert not hits


@pytest.mark.parametrize(
    ("why", "measure"),
    [("日志无 500", "http_500"), ("日志没有 5xx", "http_5xx"), ("无错误日志", "paired_errors")],
)
def test_keep_measure_and_first_visible_pair(why, measure):
    page = _page(*_card())
    (note,) = _decision(*_scenario(True, page, page), why=why)
    assert note["measure"] == measure and note["pages"][0]["issued"] == 1
    assert note["turn"] == 3 and note["pages"][0]["visible_from"] == 2


def test_later_full_display_keeps_only_the_original_page_limitation():
    a = _page("private-line", omitted=3)
    b = _page("private-line", "two", "three", "four")
    (note,) = _decision(*_scenario(True, a, b))
    assert note["turn"] == 3 and len(note["pages"]) == 1
    assert note["pages"][0]["issued"] == 1 and note["pages"][0]["available"] == 4
    assert not _decision(*_scenario(True, b))
    assert not _decision(*_scenario(True, filtered(available=2, limit=2)))


def test_reordering_receipts_changes_neither_issue_order_nor_evidence_time():
    h, r = _scenario(True, _page("private", omitted=2), _page(*_card(), omitted=3))
    u, first, a, second, b = h
    first["tool_calls"].extend(second["tool_calls"])
    notes = _decision([u, first, b, a], r)
    assert notes == _decision([u, first, a, b], r)
    part, witness = notes
    assert [p["issued"] for p in part["pages"]] == [1, 2]
    assert witness["pages"][0]["issued"] == 2 and part["turn"] == witness["turn"] == 2


@pytest.mark.parametrize("change", ["footer", "echo", "status", "name", "attachment"])
def test_bad_page_cannot_support_either_kind(change):
    h, r = _scenario(True)
    if change == "footer":
        h[-1]["content"] = h[-1]["content"].replace("3 omitted", "8 omitted")
    if change == "echo":
        fn = h[-2]["tool_calls"][0]["function"]
        fn["arguments"] = json.dumps({**json.loads(fn["arguments"]), "pod_name": "frontend-other"})
    if change == "status":
        h[-1]["status"] = "error"
    if change == "name":
        h[-1]["name"] = "other"
    if change == "attachment":
        h[-1]["images"] = ["private"]
    assert not _decision(h, r)


def test_no_fallback_to_previous_or_partial_answers():
    h, r = _scenario(True)
    r["not_causes"] = [{"object": "frontend", "why": "日志无错误"}]
    body = json.dumps(r, ensure_ascii=False)
    for text in (body[:-1], body + " next", "~~~json\n" + body + "\n~~~\npostscript"):
        assert not scope.review(h, {"role": "assistant", "content": text})
    assert not scope.review(h[:-1], {"role": "assistant", "content": body})
