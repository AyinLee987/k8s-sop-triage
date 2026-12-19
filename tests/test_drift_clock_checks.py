"""Synthetic payment and shipping lookups, without invoking Holmes or loading saved messages."""

from __future__ import annotations

import json

import pytest
from test_cart_stream import _ARGS
from test_decision_drift_observer import _choose, _inspect, _model, _tools
from test_drift_route_checks import _messages
from test_log_funnel import POD, page

from triage import decision_clocks
from triage.decision_drift_observer import DriftObserver

_PAY = "paymentservice"
_SHIP = "shippingservice"
_CLOCK = "23:59:01.003"
_STAMP = "2025-12-31T23:59:01."
_MARK = "- Container(s): Multiple containers"
_SHIPPED = "[ShipOrder] completed request"
_PAID = "Transaction processed: private"
_FAILURE = "failure private"


def _log(service, events, *, multi=False, prefix="server", link="private", source=None):
    args, data = page(total=len(events), available=len(events), limit=len(events), include=None, exclude=None)
    pod = f"{service}-private"
    args["pod_name"] = pod
    rows = []
    for stamp, marker in events:
        body = json.dumps(
            {
                "timestamp": _STAMP + stamp + "Z",
                "message": marker,
                "trace_id": link,
                "order_id": link,
                "pod": source or pod,
            }
        )
        rows.append((f"{pod}/{prefix}: " if multi else "") + body)
    footer = data.split("\n", len(events))[-1].replace(POD, pod)
    if multi:
        footer = footer.replace("Total logs", _MARK + "\nTotal logs")
    return "success", args, "\n".join([*rows, footer])


def _case(*pages, claim="Charge at " + _CLOCK, reverse=True):
    rows = _messages(*pages, table=claim)
    calls = [m["tool_calls"][0] for m in rows[:-1:2]]
    for req in calls:
        req["type"] = "function"
    replies = rows[1:-1:2]
    return [
        {"role": "user", "content": "private"},
        {"role": "assistant", "tool_calls": calls},
        *(replies[::-1] if reverse else replies),
        rows[-1],
    ]


def _run(h, *, enabled=True, compacted=False):
    actor = DriftObserver(h[:1], check_clocks=enabled, check_answer=True, **_ARGS)
    model = _model(h[1])
    _inspect(actor, model)
    _choose(actor, h[:1], model, tools=_tools())
    assert actor.clock_checks is None and actor.active
    model = _model(h[-1])
    _inspect(actor, model)
    assert actor.clock_checks is None
    _choose(actor, h[:-1], model, compacted=compacted)
    assert not actor.active
    return actor


def test_locations_in_issue_order_do_not_establish_request_identity_or_outcome():
    pay = _log(_PAY, [("001", _PAID)])
    ship = _log(_SHIP, [("0031", _SHIPPED)])
    h = _case(pay, ship)
    actor = _run(h)
    note = actor.clock_checks
    [row] = note["citations"]
    assert note["indexed_pages"] == note["log_requests"] == 2
    assert row == {
        "field": "root_causes.0.evidence.0",
        "ordinal": 1,
        "precision_ns": 1000000,
        "count": 1,
        "mixed_count": 0,
        "mixed": [],
        "matches": [
            {
                "issued": 2,
                "line": 1,
                "visible_from": 2,
                "service": _SHIP,
                "kind": "ship_end",
                "delta_ns": 100000,
            }
        ],
        "near_count": 1,
        "near": [
            {
                "issued": 1,
                "line": 1,
                "visible_from": 2,
                "service": _PAY,
                "kind": "processed",
                "delta_ns": -2000000,
            }
        ],
    }
    for sensitive in ("private", _CLOCK, "Charge", _STAMP, "trace_id", "order_id"):
        assert sensitive not in json.dumps(note)
    other = _log(_SHIP, [("0031", _SHIPPED)], link="unrelated")
    assert (
        note
        == _run(_case(pay, other, reverse=False, claim="Cannot confirm Charge at " + _CLOCK)).clock_checks
    )
    failure = _log(_PAY, [("001", _FAILURE)])
    [new] = _run(_case(failure, ship)).clock_checks["citations"]
    assert new["near"][0]["kind"] == "other" and new["matches"] == row["matches"]
    note.clear()
    assert actor.clock_checks and actor.answer_checks and not actor.first_verified
    _choose(actor, h[:-1], _model(h[-1]))
    assert actor.clock_checks is None


def test_mixed_only_server_prefix_and_no_duplicate_credit():
    single = _log(_SHIP, [("003", _SHIPPED)])
    mixed = _log(_SHIP, [("003", _SHIPPED), ("0034", _SHIPPED)], multi=True)
    side = _log(_SHIP, [("0031", _SHIPPED)], multi=True, prefix="sidecar")
    result = _run(_case(mixed, side, single)).clock_checks
    assert result["log_requests"] == 3 and result["indexed_pages"] == 2
    [c] = result["citations"]
    assert c["count"] == c["mixed_count"] == 1
    assert c["matches"][0]["issued"] == 3
    assert (c["mixed"][0]["issued"], c["mixed"][0]["line"]) == (1, 2)


def test_near_boundary_caps_and_same_batch_duplicate_tie():
    many = _log(
        _SHIP, [("003", _SHIPPED)] * 14 + [("004", _SHIPPED), ("006", _SHIPPED), ("006001", _SHIPPED)]
    )
    h = _case(many, many, claim=_CLOCK + " " + _CLOCK)
    first, second = _run(h).clock_checks["citations"]
    assert second == {**first, "ordinal": 2}
    assert first["count"] == 14 and len(first["matches"]) == 12
    assert [m["line"] for m in first["near"]] == [15, 16]
    assert all(m["issued"] == 1 for m in first["matches"] + first["near"])


@pytest.mark.parametrize(
    "problem", ["source", "footer", "duplicate", "echo", "status", "clock", "side", "pod", "truncated"]
)
def test_no_admissible_pages_is_distinct_from_no_time_matches(problem):
    h = _case(
        _log(
            _SHIP,
            [("003", _SHIPPED)],
            source="other" if problem == "source" else None,
            multi=problem == "side",
            prefix="sidecar",
        )
    )
    reply = h[2]
    replacements = {
        "footer": ("Display: Showing all 1", "Display: Showing all 2"),
        "duplicate": ("Total logs", "- Pod: elsewhere\nTotal logs"),
        "echo": ("boutique", "other"),
        "clock": (_STAMP + "003Z", "2020-01-01T00:00:00Z"),
        "pod": ("- Pod: shippingservice", "- Pod: paymentservice"),
        "truncated": ("=" * 80, "===="),
    }
    if problem in replacements:
        reply["content"] = reply["content"].replace(*replacements[problem], 1)
    if problem == "status":
        reply["status"] = "error"
    assert decision_clocks._review(h) == {
        "state": "not_checked",
        "reason": "no_pages",
        "recognized": 1,
        "log_requests": 1,
        "indexed_pages": 0,
    }
    other = _case(_log(_SHIP, [("015", _SHIPPED)]))
    checked = decision_clocks._review(other)
    assert checked["state"] == "checked" and checked["citations"][0]["count"] == 0


@pytest.mark.parametrize("value", [False, 1, None, "yes"])
def test_explicit_selection_only(value):
    h = _case(_log(_PAY, [("003", _PAID)]))
    actor = _run(h, enabled=value)
    assert actor.answer_checks and actor.clock_checks is None


def test_unverified_or_failed_reader_does_not_affect_delivery(monkeypatch):
    h = _case(_log(_PAY, [("003", _PAID)]))
    assert _run(h, compacted=True).clock_checks is None
    regular = _run(h, enabled=False)

    def fail(*_):
        raise RuntimeError("private")

    monkeypatch.setattr(decision_clocks, "_review", fail)
    actor = _run(h)
    assert actor.clock_checks is None
    assert (actor.answer_checks, actor.first_verified, actor.current) == (
        regular.answer_checks,
        regular.first_verified,
        regular.current,
    )


@pytest.mark.parametrize("zone", ["+0800", "-0530", "+08", "+08:1", "+25:00", "-00:00", "z"])
def test_unsupported_offset_never_becomes_an_unzoned_match(zone):
    h = _case(_log(_PAY, [("003", _PAID)]), claim=_CLOCK + zone)
    assert decision_clocks._review(h)["recognized"] == 0


def test_explicit_offset_changes_the_reference_time():
    h = _case(_log(_PAY, [("003", _PAID)]), claim="07:59:01.003+08:00")
    assert decision_clocks._review(h)["citations"][0]["count"] == 1


def test_missing_exclusion_is_checked_in_only_the_supported_direction():
    h = _case(_log(_PAY, [("003", _PAID)]))
    fn = h[1]["tool_calls"][0]["function"]
    args = json.loads(fn["arguments"])
    del args["exclude_filter"]
    fn["arguments"] = json.dumps(args)
    assert decision_clocks._review(h)["citations"][0]["count"] == 1
    h = _case(_log(_PAY, [("003", _PAID)]))
    h[2]["content"] = h[2]["content"].replace(', "exclude_filter": null', "")
    assert decision_clocks._review(h)["reason"] == "no_pages"


@pytest.mark.parametrize("include,exclude", [("Charge", None), ("Charge", "[opaque]"), (".*", "processed")])
def test_contradiction_with_any_supported_literal_suppresses_page(include, exclude):
    args, data = page(total=4, matched=2, excluded=1, available=1, include=include, exclude=exclude)
    _, _, content = _log(_PAY, [("003", _PAID)])
    args["pod_name"] = _PAY + "-private"
    data = content.split("\n", 1)[0] + "\n" + data.split("\n", 1)[1].replace(POD, args["pod_name"])
    h = _case(("success", args, data))
    assert decision_clocks._review(h)["reason"] == "no_pages"


def _from_start(end="", *, start=_STAMP + "003Z", stamps=None):
    status, args, text = _log(_SHIP, [("003", _SHIPPED)])
    args.update(start_time=start, end_time=end)
    if stamps:
        row, footer = text.split("\n", 1)
        text = "\n".join([row.replace(_STAMP + "003Z", stamp) for stamp in stamps] + [footer])
        args["limit"] = len(stamps)
        text = text.replace(
            "Total logs found before filtering: 1", f"Total logs found before filtering: {len(stamps)}"
        )
        text = text.replace("Showing all 1 logs", f"Showing all {len(stamps)} logs")
    text = text.replace(
        "-60 (UTC) to now (UTC)\n  Started: 1 minute before end time",
        f"{start} (UTC) to {end or 'now'} (UTC)",
    )
    return status, args, text


@pytest.mark.parametrize("end", [None, ""])
@pytest.mark.parametrize("zone", ["Z", "+00:00"])
def test_open_utc_bounds_use_visible_rows_only_even_if_clocks_cross_a_second(end, zone):
    stamps = [
        _STAMP + "002999999Z",
        _STAMP + "003Z",
        "2025-12-31T23:59:59.999999999Z",
        "2026-01-01T00:00:00Z",
        "2026-01-01T00:00:00.000000001Z",
    ]
    page = _from_start(end, start=_STAMP + "003" + zone, stamps=stamps)
    h = _case(page, claim=_CLOCK + " 00:00:00.000")
    first, last = _run(h).clock_checks["citations"]
    assert [x["line"] for x in first["matches"]] == [2]
    assert [x["line"] for x in last["matches"]] == [4, 3]


@pytest.mark.parametrize(
    "problem",
    [
        "mismatch_empty",
        "mismatch_null",
        "zero",
        "space",
        "literal",
        "absent",
        "missing_execution",
        "future",
        "foreign",
        "wrong_range",
    ],
)
def test_open_query_does_not_infer_original_arguments_or_recover_a_bad_clock(problem):
    end = {"zero": "0", "space": " ", "literal": "null", "mismatch_null": None}.get(problem, "")
    start = {"future": "2026-01-01T00:00:01Z", "foreign": _STAMP + "003+01:00"}.get(problem, _STAMP + "003Z")
    status, args, text = _from_start(end, start=start)
    if problem == "missing_execution":
        text = text.replace("- Query executed at:", "- Unknown:")
    if problem == "wrong_range":
        text = text.replace("to now (UTC)", "to 2026-01-01T00:00:00Z (UTC)")
    if problem == "absent":
        del args["end_time"]
    h = _case((status, args, text))
    if problem.startswith("mismatch"):
        fn = h[1]["tool_calls"][0]["function"]
        fn["arguments"] = json.dumps({**args, "end_time": None if end == "" else ""})
    assert decision_clocks._review(h)["reason"] == "no_pages"


def test_open_and_closed_duplicate_use_the_first_issued_page_in_either_order():
    first = _from_start()
    second = _from_start(end="2025-12-31T23:59:55Z")
    for reverse in (True, False):
        result = _run(_case(first, second, reverse=reverse)).clock_checks
        assert result["indexed_pages"] == 2
        [citation] = result["citations"]
        assert citation["count"] == 1 and citation["matches"][0]["issued"] == 1


def test_limits_and_unreadable_or_no_clocks():
    pay = _log(_PAY, [("003", _PAID)])
    assert decision_clocks._review(_case(pay, claim="no clock")) == {
        "state": "checked",
        "recognized": 0,
        "citations": [],
    }
    assert decision_clocks._review(_case(pay, claim=(_CLOCK + " ") * 129))["reason"] == "limit"
    assert decision_clocks._review(_case(pay, claim="a" * 131072))["reason"] == "length"
    h = _case(pay)
    h[-1]["content"] = "malformed private"
    assert decision_clocks._review(h) == {"state": "not_checked", "reason": "format"}
