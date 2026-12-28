import csv
from pathlib import Path

import pytest

from scripts import empty_cart_interval as m


def test_orders_have_more_than_one_time_consistent_explanation():
    windows = [(0, 9, "a"), (1, 12, "b")]
    pay = [(2, "a"), (5, "b")]
    ship = [(3, 4), (6, 7)]
    mail = [(8, 9), (10, 11)]
    args = (windows, pay, ship, mail)
    assert m.matches(*args, currency=False) == [(1, 6), (4, 3)]
    assert m.matches(*args, currency=True) == [(4, 3)]
    assert m.matches(windows, [(2, "b"), (5, "a")], ship, mail, currency=True) == [
        (1, 6)
    ]
    assert m.matches(windows, [(2, "c"), (5, "b")], ship, mail, currency=True) == []
    assert m.matches(windows, [(5, "a"), (6, "b")], ship, mail, currency=False) == []
    with pytest.raises(ValueError):
        m.matches(windows, pay, ship, mail[:1], currency=True)


def test_shared_currency_does_not_separate_requests():
    args = (
        [(0, 9, "a"), (1, 12, "a")],
        [(2, "a"), (5, "a")],
        [(3, 4), (6, 7)],
        [(8, 9), (10, 11)],
    )
    assert (
        m.matches(*args, currency=True)
        == m.matches(*args, currency=False)
        == [(1, 6), (4, 3)]
    )


def test_recipient_is_not_a_substring():
    def recv(a):
        return m.Marker(
            1,
            "received",
            2,
            f"A request to send order confirmation email to {a} has been received.",
        )

    def sent(a):
        return m.Marker(2, "sent", 3, f'order confirmation email sent to "{a}"')

    assert m.same_recipient(recv("a"), sent("a"))
    assert not m.same_recipient(recv("a"), sent("ba"))
    assert not m.same_recipient(recv("ba"), sent("a"))
    assert not m.same_recipient(recv(""), sent(""))
    with pytest.raises(ValueError):
        m.choose({(1, 1): recv("a")}, 1, 1, "sent")


def test_public_numbers_are_bounded():
    with (
        Path(__file__).resolve().parents[1] / "docs" / "EMPTY_CART_INTERVAL.csv"
    ).open(encoding="utf8", newline="") as f:
        reader = csv.DictReader(f)
        assert tuple(reader.fieldnames) == m.HEADER
        data = list(reader)
    assert len(data) == len({r["run"] for r in data}) == 24
    assert sum(int(r["prose_turns"]) for r in data) == 76
    assert sum(int(r["cart_mentions"]) for r in data) == 76
    assert sum("C" in r["mentions"] for r in data) == 16
    assert sum("E" in r["mentions"] for r in data) == 23
    assert [r["run"] for r in data if r["reading"] == "whole"] == ["FL02-r1", "FL03-r2"]
    assert [int(r["delta_ns"]) for r in data if r["delta_ns"]] == [
        444265603,
        496331582,
        339617055,
        334835543,
        372684397,
    ]
    for row in data:
        tag, offset, refs = m.TARGETS.get(row["run"], ("other", -1, ()))
        assert (row["reading"], int(row["focus"])) == (tag, offset)
        if refs:
            assert 0 < int(row["visible"]) <= int(row["final_turn"])
            assert int(row["cart_lines"]) > 0
    assert data[0]["choices"] == "90418581|444265603"
    assert data[0]["with_currency"] == data[0]["delta_ns"]
    assert (
        data[3]["old_pair_ns"] == "319876" and data[3]["distance_ns"] == "370270787255"
    )
