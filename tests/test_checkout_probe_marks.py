import json

import pytest

from scripts import checkout_probe_marks as marks


def lane(idx, base):
    messages = [
        f'[PlaceOrder] user_id="lab-check-00-0{idx}" user_currency="USD"',
        f"payment went through (transaction_id: 10000001-2030-4010-a000-{idx:012d})",
        'order confirmation email sent to "x@example.invalid"',
    ]
    return "\n".join(
        json.dumps(
            {
                "message": msg,
                "severity": "info",
                "timestamp": f"2026-10-03T08:13:0{base}.{(i + 1) * 10:03d}Z",
            }
        )
        for i, msg in enumerate(messages)
    )


def bind(a, b):
    return marks.bind(
        {"B": a, "A": b},
        [("B", "lab-check-00-00", 11000000), ("A", "lab-check-00-01", 11000000)],
    )


def test_isolated_checkout_omits_confirmation_and_ids():
    result = bind(lane(0, 0), lane(1, 1))
    assert result == [[0, 10000000, 20000000], [1000000000, 1010000000, 1020000000]]
    assert marks.verify(result, [11000000, 11000000]) == [10000000] * 2


@pytest.mark.parametrize(
    "change",
    [
        lambda b: b.splitlines()[1],
        lambda b: b + "\n" + b,
        lambda b: b.replace("00-01", "00-02"),
        lambda b: b.replace("a000-000000000001", "a000-000000000000"),
        lambda b: b.replace("01.020Z", "01.001Z"),
        lambda b: b.replace("01.030Z", "01.999Z"),
        lambda b: b.replace("info", "warn"),
        lambda b: b.replace("order confirmation", "bad confirmation"),
        lambda b: b.replace("USD", "EUR"),
        lambda b: b.replace("@example.invalid", "@example.org"),
        lambda b: b.replace('{"message"', '{"message":"", "message"'),
    ],
)
def test_reject_extra_missing_or_ambiguous_order(change):
    with pytest.raises(ValueError):
        bind(lane(0, 0), change(lane(1, 1)))


def test_reject_overlap_and_clock_inversion():
    with pytest.raises(ValueError):
        bind(lane(0, 1), lane(1, 0))
    with pytest.raises(ValueError):
        bind(lane(0, 1), lane(1, 1))


def test_new_bind_keeps_signed_gaps_and_requires_confirmation_owner():
    a = lane(0, 0).replace("00.020Z", "00.008Z").replace("x@", "lab-check-00-00@")
    b = lane(1, 1).replace("x@", "lab-check-00-01@")
    schedule = [("B", "lab-check-00-00", 11000000), ("A", "lab-check-00-01", 11000000)]
    with pytest.raises(ValueError, match="application clock"):
        marks.bind({"A": b, "B": a}, schedule)
    raw = marks.bind({"A": b, "B": a}, schedule, wall_origin=0)
    assert raw[0][1] - raw[0][0] == -2_000_000
    with pytest.raises(ValueError, match="confirmation"):
        marks.bind({"A": lane(1, 1), "B": a}, schedule, wall_origin=0)
    with pytest.raises(ValueError, match="origin"):
        marks.bind({"A": b, "B": a}, schedule, wall_origin=True)
