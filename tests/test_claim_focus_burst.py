"""A nearby call outside a cited failure group must never support its attribution."""

import json
from copy import deepcopy

import pytest
from test_cart_rpc_rejection import CART, CONVERT, PRIVATE, QUOTE
from test_claim_focus_guards import base
from test_failure_timing import cart, done, ok
from test_frontend_failures import SECRET
from test_visible_failures import logs

from triage import (
    cart_rpc_review,
    claim_focus,
    failure_timing,
    frontend_failures,
    trajectory,
)


def _error(row, reason):
    obj = {**row, "severity": "error", "error": reason, "message": "request error"}
    del obj["http.resp.status"]
    del obj["http.resp.took_ms"]
    return obj


def _install(raw, rows, n=0, omitted=0):
    params, body = logs(*rows, pod_name="frontend-abc", omitted=omitted)
    raw["messages"][1 + n * 2]["tool_calls"][0]["function"]["arguments"] = json.dumps(params)
    raw["messages"][2 + n * 2]["content"] = body
    raw["tool_calls"][n]["result"].update(data=body, params=params.copy())


def _case():
    raw = base(False)
    outside = done(7, 30000000, **{"http.resp.took_ms": 10})
    rows = cart()
    _install(raw, [_error(outside, QUOTE), outside, _error(rows[0], CART), *rows])
    return raw


def _inspect(raw):
    before = deepcopy(raw)
    focus = claim_focus.project(raw)
    assert raw == before
    assert focus["state"] == "separated"
    md = claim_focus.markdown(focus)
    assert all(
        t not in md + json.dumps(focus) for t in (SECRET, PRIVATE, "frontend-abc", "2026-01", "http.req.id")
    )
    assert [v["role"] for v in focus["roots"]] == ["primary", "secondary"]
    return focus["failure"], md


@pytest.mark.parametrize("swap", [True, False])
def test_isolate_four_cited_failures_from_fifth_quote_error(swap):
    raw = _case()
    if swap:
        raw["tool_calls"].reverse()
    failed, md = _inspect(raw)
    assert failed["call"] == (2 if swap else 1) and failed["visible_from"] == 2
    assert failed["page_counts"] == {"caller": 2, "unpaired": 3, "unrecognized": 0}
    assert failed["burst_groups"] == [
        {
            "state": "caller",
            "rpc": "cartservice.GetCart",
            "code": "Unavailable",
            "count": 1,
            "error_line": 3,
            "completion_line": 4,
        },
        {"state": "unpaired", "count": 3, "completion_line": 5},
    ]
    assert "GetQuote" not in md and "GetCart" in md and "第 3 行" in md
    assert "4 笔失败" in md and failed["reported_service"] == "shippingservice"


@pytest.mark.parametrize(
    "reason,site",
    [
        (CART, "cartservice.GetCart"),
        (QUOTE, "shippingservice.GetQuote"),
        (CONVERT, "currencyservice.Convert"),
        (PRIVATE, None),
    ],
)
@pytest.mark.parametrize("twice", [True, False])
def test_one_request_cannot_become_two_witnesses(reason, site, twice):
    raw = base(False)
    rows = cart()
    data = [_error(rows[0], reason), rows[0]]
    _install(raw, data * (2 if twice else 1) + rows[1:], omitted=1)
    failed, _ = _inspect(raw)
    pair, remaining = failed["burst_groups"]
    assert pair["state"] == ("caller" if site else "unrecognized")
    assert pair.get("rpc") == site and pair["count"] == 1
    assert remaining["state"] == "unpaired" and remaining["count"] == 3


@pytest.mark.parametrize("case", ["other", "repeat", "reversed", "missing"])
def test_another_page_or_an_error_after_completion_cannot_fix_a_pair(case):
    raw = base(False)
    rows = cart()
    error = _error(rows[0], QUOTE)
    _install(raw, rows + ([error] if case == "reversed" else []))
    extras = {"other": [error], "repeat": [error, rows[0]], "reversed": [], "missing": []}[case]
    _install(raw, [*extras, ok(11, ms=502)], 1)
    failed, md = _inspect(raw)
    assert failed["burst_groups"] == [{"state": "unpaired", "count": 4, "completion_line": 1}]
    assert "GetQuote" not in md


def test_preserve_multiple_real_call_sites_and_distinguish_unknown_errors():
    raw = base(False)
    rows = cart()
    _install(
        raw,
        [
            r
            for row, reason in zip(rows, (CART, QUOTE, CONVERT, PRIVATE), strict=True)
            for r in (_error(row, reason), row)
        ],
    )
    failed, md = _inspect(raw)
    assert [g.get("rpc") for g in failed["burst_groups"]] == [
        "cartservice.GetCart",
        "shippingservice.GetQuote",
        "currencyservice.Convert",
        None,
    ]
    assert all(name in md for name in ("GetQuote", "GetCart", "Convert", "服务端入口"))


def _timing(raw):
    trace = trajectory.review(raw)
    fact = frontend_failures.evidence(raw, trace["events"])[0]
    return trace, {"method": "GET", "kind": fact["kind"], "path": fact["path"], "failed": fact}


@pytest.mark.parametrize(
    "change",
    [
        "target",
        "member",
        "timestamp",
        "span",
        "other_call",
        "visible",
        "count",
        "route",
        "card",
        "method",
        "archive",
        "repeat_count",
    ],
)
def test_cannot_match_by_count_or_position_alone(monkeypatch, change):
    raw = _case()
    trace, timing = _timing(raw)
    assert cart_rpc_review._burst_groups(raw, trace, timing)
    if change in ("target", "member", "timestamp"):
        selected = failure_timing._selection(raw, trace["events"], timing["failed"])
        key = next(iter(selected.members))
        if change == "target":
            from dataclasses import replace

            selected = replace(selected, target=selected.target + 1)
        elif change == "member":
            selected.members["absent"] = selected.members.pop(key)
        else:
            selected.members[key] += 1
        monkeypatch.setattr(failure_timing, "_selection", lambda *_: selected)
    elif change == "repeat_count":
        other = [done(i, 50000000 + i, **{"http.resp.took_ms": 3}) for i in range(21, 25)]
        _install(raw, cart() + other)
        trace, timing = _timing(raw)
    elif change == "archive":
        raw["tool_calls"][0]["result"]["data"] += PRIVATE
    elif change in ("route", "card", "method"):
        key, value = {"route": ("path", "/"), "card": ("kind", "card_rejection"), "method": ("method", "POST")}[
            change
        ]
        timing[key] = value
    else:
        key = {"span": "span_ms", "visible": "visible_from", "other_call": "call", "count": "count"}[change]
        timing["failed"][key] += 1
    assert cart_rpc_review._burst_groups(raw, trace, timing) is None


def test_do_not_substitute_page_totals_after_one_conflict():
    raw = _case()
    changed = {**cart()[0], "severity": "notice"}
    _install(raw, [changed, ok(11, ms=502)], 1)
    fields, md = _inspect(raw)
    assert "burst_groups" not in fields and fields["page_counts"]["caller"] == 1
    assert "无法逐笔核对" in md and "GetQuote" not in md
