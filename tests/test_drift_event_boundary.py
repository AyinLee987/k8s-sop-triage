"""A marker inside a named second is different from one after that full second."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_log_funnel import POD, STAMP, page
from test_log_selection_observer import _history

from scripts import drift_event_boundary as audit
from triage.log_time import NS, timestamp_ns

_PAY = "paymentservice"
_EMAIL = "emailservice"
_CUT = "00:01:30"
_NOW = "2026-01-01T00:01:55Z"
_TIME = timestamp_ns("2026-01-01T00:01:30Z")


def _row(service, offset, **edits):
    if service == _PAY:
        r = {
            "name": service + "-server",
            "severity": "info",
            "pid": 12,
            "hostname": service + "-example",
            "time": (_TIME + offset) // 1_000_000,
            "message": audit._CHARGE + json.dumps({"secret": "private"}),
        }
        return json.dumps({**r, **edits})
    seconds, nanos = divmod(_TIME + offset, NS)
    r = {
        "name": service + "-server",
        "timestamp": "stamp",
        "severity": "INFO",
        "message": "A request to send order confirmation email to private has been received.",
    }
    return json.dumps({**r, **edits}).replace('"stamp"', f"{seconds}.{nanos:09d}")


def _page(service, *rows, suffix="example", when=_NOW, omitted=0):
    available = len(rows) + omitted
    params, text = page(total=available, include=None, exclude=None, limit=len(rows), available=available)
    params["pod_name"] = service + "-" + suffix
    text = (
        "\n".join([*rows, *text.splitlines()[len(rows) :]])
        .replace(POD, params["pod_name"])
        .replace(STAMP, when)
    )
    return "success", (params, text)


def _example(*pages, batch=1):
    return [*_history(*pages, batch=batch), {"role": "assistant", "content": "final"}]


def _compare(h, service=_EMAIL, clock=_CUT):
    before = deepcopy(h)
    result = audit.compare(h, service, service + "-example", clock)
    assert before == h
    assert all(
        w not in str(result) for w in ("private", "hostname", "-example", "boutique", "2026-", "tool_call_id")
    )
    return result


@pytest.mark.parametrize("service", [_PAY, _EMAIL])
@pytest.mark.parametrize("delta", [-NS, 0, 183_000_000, 999_000_000, NS, NS + 1_000_000])
def test_move_only_the_event_and_keep_all_counts_identical(service, delta):
    result = _compare(_example(_page(service, _row(service, delta))), service)
    (p,) = result["pages"]
    assert p["receipt_markers"] == p["shown"] == 1 and p["omitted"] == 0
    assert result["first_after_tick"] == (2 if delta > 0 else None)
    assert result["first_after_second"] == (2 if delta >= NS else None)
    assert p["after_tick"] == ([{"line": 1, "delta_ns": delta}] if delta > 0 else [])


def test_decimal_clock_is_not_rounded_to_the_next_second():
    h = _example(_page(_EMAIL, *[_row(_EMAIL, n) for n in (1, NS - 1, NS)]))
    (p,) = _compare(h)["pages"]
    assert [e["delta_ns"] for e in p["after_tick"]] == [1, NS - 1, NS]


def test_positive_observations_are_independent_of_earlier_queries_and_tied_receipts():
    a, b = (_page(_EMAIL, _row(_EMAIL, n)) for n in (186815300, 2 * NS))
    h = _example(a, b)
    full = _compare(h)
    assert full["first_after_tick"] == 2 and full["first_after_second"] == 3
    assert _compare(_example(a))["first_after_second"] is None
    assert _compare(_example(b))["first_after_second"] == 2
    pair = _example(a, b, batch=2)
    result = _compare(pair)
    assert [p["issued"] for p in result["pages"]] == [1, 2]
    assert result["first_after_tick"] == result["first_after_second"] == 2
    pair[1:3] = reversed(pair[1:3])
    assert _compare(pair) == result


@pytest.mark.parametrize(
    "service,changes",
    [
        (_PAY, {"message": "Transaction processed: private"}),
        (_PAY, {"message": audit._CHARGE + "not-json"}),
        (_PAY, {"message": audit._CHARGE + "{}"}),
        (_PAY, {"hostname": "paymentservice-other"}),
        (_PAY, {"name": "emailservice-server"}),
        (_PAY, {"severity": "error"}),
        (_PAY, {"pid": False}),
        (_PAY, {"pid": -1}),
        (_PAY, {"level": "ERROR"}),
        (_PAY, {"service_name": "other"}),
        (_EMAIL, {"level": "ERROR"}),
        (_EMAIL, {"kubernetes.pod_name": "other"}),
        (_EMAIL, {"timestamp": _NOW}),
        (_EMAIL, {"message": "listening on port: 8080"}),
        (_EMAIL, {"message": "sent"}),
        (_EMAIL, {"container": "other"}),
        (_EMAIL, {"pod_name": "emailservice-other"}),
        (_EMAIL, {"name": "emailservice-other"}),
        (_EMAIL, {"namespace": "elsewhere"}),
        (_EMAIL, {"severity": "ERROR"}),
        (_EMAIL, {"time": 100}),
        (_EMAIL, {"timestamp": False}),
    ],
)
def test_non_target_or_malformed_rows_are_not_witnesses(service, changes):
    result = _compare(_example(_page(service, _row(service, 2 * NS, **changes))), service)
    assert result["pages"][0]["receipt_markers"] == 0 and result["first_after_tick"] is None


@pytest.mark.parametrize("clock", ["08:24", "12:30:60", "24:00:00", "01:02:03Z", "01:00:00.1", None])
def test_unsupported_clock_cannot_inherit_a_guessed_zone_or_precision(clock):
    with pytest.raises(ValueError):
        _compare(_example(_page(_EMAIL, _row(_EMAIL, NS))), clock=clock)


def test_same_name_is_not_the_same_pod_and_partial_pages_do_not_exclude_events():
    h = _example(_page(_EMAIL, _row(_EMAIL, NS), suffix="other"), _page(_EMAIL, _row(_EMAIL, -NS), omitted=1))
    result = _compare(h)
    (p,) = result["pages"]
    assert p["issued"] == 2 and p["omitted"] == 1 and result["first_after_tick"] is None


@pytest.mark.parametrize("fault", ["echo", "id", "truncated", "count", "clock", "status", "date", "outside"])
def test_wrong_source_or_unusable_page_fails_closed(fault):
    h = _example(_page(_EMAIL, _row(_EMAIL, NS if fault != "outside" else 60 * NS)))
    reply = h[1]
    if fault == "status":
        reply["status"] = "error"
    elif fault == "outside":
        pass
    elif fault == "truncated":
        reply["content"] = reply["content"][:-5]
    else:
        old, new = {
            "id": ('"tool_call_id"', '"unknown"'),
            "echo": ("emailservice-example", "emailservice-other"),
            "count": ("Showing all 1 logs", "Showing all 2 logs"),
            "clock": (_NOW, "2026-01-01T01:00:55+01:00"),
            "date": (_NOW, STAMP),
        }[fault]
        assert old in reply["content"]
        reply["content"] = reply["content"].replace(old, new, 1)
    result = _compare(h)
    assert result["first_after_tick"] is None
    if fault != "outside":
        assert not result["pages"]


def test_removing_any_page_is_not_the_same_as_losing_a_witness(monkeypatch):
    a, b, c = (_page(_EMAIL, _row(_EMAIL, delta)) for delta in (-NS, 200_000_000, 2 * NS))
    h = _example(a, b, c)
    baseline = deepcopy(h)

    def read(history):
        return {"item": _compare(history)}

    monkeypatch.setattr(audit, "_reviewed_fields", read)
    result = audit._withhold(h, read(h))
    assert h == baseline
    assert result == {
        "trials": 3,
        "effects_by_issued": {
            "item": {
                "first_after_tick": {"lost": [], "later": [2]},
                "first_after_second": {"lost": [3], "later": []},
            }
        },
    }
    tied = _example(c, c, batch=2)
    assert audit._withhold(tied, read(tied))["effects_by_issued"]["item"] == {
        "first_after_tick": {"lost": [], "later": []},
        "first_after_second": {"lost": [], "later": []},
    }


def test_two_different_utc_dates_cannot_be_pooled_by_time_of_day():
    when = "2026-01-02T00:01:55Z"
    a = _page(_PAY, _row(_PAY, NS))
    b = _page(_PAY, _row(_PAY, 86401 * NS), when=when)
    with pytest.raises(ValueError):
        _compare(_example(a, b), _PAY)
