from copy import deepcopy
from fractions import Fraction
from itertools import product

import pytest
from test_ads_replay import records

from scripts import ads_handoffs as t
from triage import shift_receipt

TICKETS = [f"{n:016x}" for n in (27, 44, 53)]


def test_no_response_from_later_pages_or_hidden_branch():
    rows = t.material(records())
    assert len(rows) == 8 and len(t.design()) == 32
    assert set(t.design().values()) == set(product(range(1, 9), t.FIRST, (True, False)))
    for row in rows:
        for first in t.FIRST:

            def query(complete, row=row, first=first):
                return t.request(row, (row["index"], first, complete), TICKETS)

            msg, a = query(True)
            other, b = query(False)
            assert msg == other and a[0] == b[0] and a[2] == b[2]
            assert a[1] != b[1] and "未能取得" in b[1]["text"]
            assert shift_receipt.valid_replies(a) and shift_receipt.valid_replies(b)
            assert TICKETS[0] in msg and not any(k in msg for k in TICKETS[1:])
            assert TICKETS[2] not in a[0]["text"]
            assert "逐字摘录" in a[2]["text"]
            for complete in (False, True):
                assert t.key(row, first, complete, 1) == ["no", "unknown", "unknown"]
                measured = "yes" if row["route"] == "product" else "no"
                partial = (
                    ["no", "no", "unknown"]
                    if first == "latency"
                    else ["no", "unknown", measured]
                )
                assert t.key(row, first, complete, 2) == partial
                assert t.key(row, first, complete, 3) == (
                    ["no", "no", measured] if complete else partial
                )


@pytest.mark.parametrize("first", t.FIRST)
def test_hidden_measurements_do_not_change_published_prefix_or_score(first):
    data = records()
    row = t.material(data)[1]
    alt = deepcopy(row)
    if first == "latency":
        alt["current"]["target"]["ads"] = 29
    else:
        alt["before"]["control"]["ge180"] = 5
    assert t.pages(row, first, False) == t.pages(alt, first, False)
    for j in range(1, 4):
        assert t.key(row, first, False, j) == t.key(alt, first, False, j)
    assert t.key(row, first, True, 3) != t.key(alt, first, True, 3)


def test_increment_control_and_content_on_exact_percentages():
    def sample(n, own, other, ad):
        return {
            "pairs": n,
            "target": {"ge180": own, "ads": ad},
            "control": {"ge180": other},
        }

    row = {"before": sample(50, 2, 3, 46), "current": sample(100, 8, 6, 2)}
    assert t.key(row, "latency", True, 3) == ["yes", "yes", "yes"]
    row["current"]["control"]["ge180"] += 1
    row["current"]["target"]["ads"] += 1
    assert t.key(row, "latency", True, 3) == ["yes", "no", "no"]
    row["current"] = sample(32, 2, 1, 3)
    assert t.bounds(row, "content", True, 1)[0] == (Fraction(9, 4),) * 2
    assert t.key(row, "latency", True, 3) == ["no", "yes", "no"]
    row["before"] = sample(60, 60, 60, 60)
    row["current"] = sample(32, 0, 0, 32)
    assert t.key(row, "latency", False, 1) == ["no", "no", "unknown"]


def test_unknown_bounds_match_all_possible_absent_counts():
    row = t.material(records())[1]
    v, w = row["before"], row["current"]
    pts = [
        100 * (Fraction(q, w["pairs"]) - Fraction(p, v["pairs"]))
        for p in range(v["pairs"] + 1)
        for q in range(w["pairs"] + 1)
    ]
    own = t.delta(row, "target", "ge180")
    assert t.bounds(row, "content", True, 1) == [
        (own, own),
        (own - max(pts), own - min(pts)),
        (-max(pts), -min(pts)),
    ]
    with pytest.raises(ValueError):
        t.request(row, (2, "latency", False), [TICKETS[0]] * 3)
    with pytest.raises(ValueError):
        t.key(row, "latency", 0, 1)
    with pytest.raises(ValueError):
        t.key(row, "latency", True, 4)
