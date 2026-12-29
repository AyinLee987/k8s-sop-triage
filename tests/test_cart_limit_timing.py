import pytest

from scripts import cart_limit_timing as t


def test_unique_suffix_required():
    mark = "a\nb\nc"
    assert t.newer(mark, "b\nc\nd\ne") == "d\ne"
    for bad in ("a\nb", "c\nd", "b\nc\nb\nc"):
        with pytest.raises(ValueError):
            t.newer(mark, bad)


def test_last_two_aggregates():
    def line(n):
        return t.locust_pages._format(
            "", "Aggregated", str(n), "0(0.00%)", "30", "1", "99", "20", "3.00", "0.00"
        )

    lines = ["other", line(112), line(113), line(122)]
    assert t.counters(lines) == [[113, 0], [122, 0]]
    for bad in (lines[:2], [*lines, "Aggregated"]):
        with pytest.raises(ValueError):
            t.counters(bad)


def pair():
    return [
        {"start": 8 * t.NS, "end": 9 * t.NS, "seen": 2, "totals": [[256, 0], [262, 0]]},
        {
            "start": 99 * t.NS,
            "end": 100 * t.NS,
            "seen": 28,
            "totals": [[510, 0], [516, 1]],
        },
    ]


def test_rate_uses_host_read_midpoints():
    assert t.inside(*pair()) == {"count": 254, "failed": 1, "span_ns": 91 * t.NS}


@pytest.mark.parametrize(
    "key,value",
    [
        ("seen", 32),
        ("seen", 1),
        ("seen", True),
        ("start", 0),
        ("end", 101 * t.NS + 1),
        ("totals", [[200, 0], [207, 0]]),
        ("totals", [[510, 0], [510, 0]]),
        ("totals", [[510, 0], [516, 7]]),
        ("totals", [[510, 1], [516, 0]]),
    ],
)
def test_counter_reset_stale_or_outside_the_run(key, value):
    first, last = pair()
    last[key] = value
    with pytest.raises(ValueError):
        t.inside(first, last)
