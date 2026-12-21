"""Two exports of synthetic local traffic, with distinct alias spaces."""

import json
from pathlib import Path

import pytest

from experiments.business.product_wire import compare
from triage.product_spans import review


def _capture(index=0):
    path = Path(__file__).with_name("fixtures") / "product_wire_windows.json"
    return json.loads(path.read_text(encoding="utf-8"))[index]


def _rows():
    cap = _capture()
    t = cap["tickets"]
    return [row for b in cap["batches"] for row in b], [x["parent"] for x in t], t


@pytest.mark.parametrize("index", [0, 1])
def test_local_otlp(index):
    result = compare(_capture(index), partial=bool(index))
    assert result["children_in_earlier_batch"] == 3
    assert result["zero_width_rpc"] == [17, 16][index]
    assert result["accepted"] == 31 - index
    assert result["trace_only"][-1]["timing"] == "unresolved"
    if index:
        assert result["trace_only"][-1]["seen_errors"] == []
        assert result["with_receipts"][-1] == {"receipt": "missing", "observed": 10}
    else:
        assert result["exchanged_parents"] == {"wrong_by_edge": 2, "caught_with_receipts": 2}
        assert result["with_receipts"][-1]["confirmed_detail_attempt"] == 5


def test_removing_any_child_is_local_to_its_owner():
    rows, keys, t = _rows()
    base = review([rows], keys, receipts=t)
    for k, ticket in enumerate(t):
        for rpc in ticket["received"]:
            filtered = [r for r in rows if r["id"] != rpc["id"]]
            expected = base.copy()
            expected[k] = {"receipt": "missing", "observed": len(ticket["received"]) - 1}
            assert review([filtered], keys, receipts=t) == expected
            seen = review([filtered], keys)[k]
            assert seen["confirmed_detail_attempt"] is None and seen["receipt"] == "unverified"


def test_order_is_the_service_record_not_an_alias_or_a_sort_on_time():
    rows, keys, t = _rows()
    receipt = t[-1]["received"]
    span = {c["id"]: c for c in rows}
    for i, r in enumerate(receipt):
        span[r["id"]].update(start_ns=2 * i, end_ns=2 * i + 1)
    page = next(r for r in rows if r["parent"] == keys[-1])
    page.update(start_ns=0, end_ns=200)
    assert review([rows], keys, receipts=t)[-1]["timing"] == "ordered"
    for end in (0, 1):
        span[receipt[-2]["id"]].update(start_ns=0, end_ns=end)
        answer = review([rows], keys, receipts=t)[-1]
        assert answer["timing"] == "clock_conflict"
        assert answer["confirmed_detail_attempt"] == 5
    receipt[5], receipt[-2] = receipt[-2], receipt[5]
    with pytest.raises(ValueError):
        review([rows], keys, receipts=t)


def test_repeated_delivery_and_nonidentical_rows():
    rows, keys, t = _rows()
    assert review([rows, rows], keys[::-1], receipts=t) == review([rows], keys, receipts=t)[::-1]
    failure = next(r for r in rows if r["code"] == 14)
    with pytest.raises(ValueError):
        review([rows, [dict(failure, code=0)]], keys)
    failure["code"] = 0
    checked = review([rows], keys, receipts=t)
    assert sorted(r["receipt"] for r in checked) == ["conflict", "matched", "matched"]


def test_unobserved_children_and_missing_page_are_distinct():
    rows, keys, t = _rows()
    pages = [r for r in rows if "bytes" in r]
    assert all(r["timing"] == "no_calls" for r in review([pages], keys))
    assert all(r["receipt"] == "missing" for r in review([pages], keys, receipts=t))
    for page in pages:
        with pytest.raises(ValueError):
            review([[r for r in rows if r != page]], keys)
        with pytest.raises(ValueError):
            review([rows, [dict(page, id=999)]], keys)


def test_inconsistent_binding_and_receipts():
    rows, keys, t = _rows()
    with pytest.raises(ValueError):
        review([rows], keys, receipts=t[:2] + t[:1])
    with pytest.raises(ValueError):
        review([rows], keys, receipts=[*t[:2], dict(t[-1], parent=True)])
    t[-1]["bytes"] += 1
    assert review([rows], keys, receipts=t)[-1] == {"receipt": "conflict", "observed": 11}
    t[-1]["received"][-1]["id"] = t[0]["received"][0]["id"]
    with pytest.raises(ValueError):
        review([rows], keys, receipts=t)


@pytest.mark.parametrize(
    "change",
    [
        {"parent": 999},
        {"id": True},
        {"code": False},
        {"code": 17},
        {"parent": None},
        {"start_ns": -1},
        {"end_ns": 1.5},
        {"method": "unknown"},
        {"identifier": "private"},
    ],
)
def test_rejects_unsafe_projection_without_echoing_input(change):
    rows, keys, t = _rows()
    next(r for r in rows if "bytes" not in r).update(change)
    with pytest.raises(ValueError, match="^invalid or inconsistent product trace$"):
        review([rows], keys, receipts=t)


@pytest.mark.parametrize("name", ["flushed", "stopped", "sdk_errors", "offered", "rejected"])
def test_round_trip_accounting_is_not_inferred_from_spans(name):
    data = _capture(1)
    data[name] = 0
    with pytest.raises(ValueError):
        compare(data, partial=True)
