import pytest

from scripts import cart_coexist as c


def sample(whole, cart, primary):
    return {
        "window": 1,
        "seq": 1,
        "invalid": False,
        "read": [0, cart * c.MS],
        "recommend": [cart * c.MS, (cart + primary) * c.MS],
        "parent_ns": whole * c.MS,
        "outer_ns": whole * c.MS,
    }


@pytest.mark.parametrize(
    ("request_ms", "cart", "primary", "eligible", "hit"),
    [
        (360, 25, 180, False, False),
        (350, 25, 180, True, True),
        (330, 100, 179, False, False),
        (350, 24, 180, True, False),
    ],
)
def test_precise_boundaries(request_ms, cart, primary, eligible, hit):
    d = c.judge(sample(request_ms, cart, primary), 25)
    assert d["eligible"] == eligible and d["hit"] == hit
    assert not d["below"]


def test_unknown_stays_unknown_even_if_shorter_than_both_segments():
    rows = [
        sample(220, 30, 185),
        {"window": 1, "seq": 2, "invalid": True, "outer_ns": 200 * c.MS},
    ]
    d = c.summarize(rows, 25)
    assert (d["confirmed"], d["possible"], d["possible_with_clock_bound"]) == (1, 2, 1)
    assert d["unknown"] == 1 and d["qualified"] == 1


def test_reject_overlap_even_if_both_spans_fit_parent():
    row = sample(350, 25, 180)
    row["recommend"][0] -= 1
    with pytest.raises(ValueError):
        c.judge(row, 25)


def test_get_alone_and_archive_unknowns():
    d = c.verified()
    for level in ("25", "50", "100"):
        whole = d["groups"]["all"][level]
        assert whole["unknown"] == 4 and not whole["below"]
        summaries = [d["groups"]["window" + str(i)][level] for i in range(1, 9)]
        assert sum(v["confirmed"] for v in summaries) == whole["confirmed"]
    first = d["rows"][1]
    assert c.judge(first, 25)["cart_ns"] == 83624598
    assert first["parent_ns"] == 817068847
