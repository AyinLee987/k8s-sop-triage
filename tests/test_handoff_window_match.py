"""Test clock choices, collisions, and the immutable reconstruction."""

from itertools import product

import pytest

from scripts import handoff_window_match as m


def event(k, route=0, ms=11):
    return m.Event(k * m.MS, k * m.MS - 100, route, ms, 200, False, False, k)


def test_start_clocks_and_ordering_are_independent():
    rows = list(map(event, [-5, 0, 2, 1, 10, 1000]))
    v = m.variants(rows, 2, 1)
    assert v["container_file"] == [rows[1], rows[2]]
    assert v["container_ordered"] == [rows[1], rows[3]]
    assert v["application_file"] == [rows[2], rows[3]]
    assert v["application_ordered"] == [rows[3], rows[2]]
    assert (
        rows[-1] not in v["container_nominal"] and rows[-1] in v["application_nominal"]
    )


def test_exhaustive_all_and_only_contiguous_matches():
    for pattern in product((0, 1), repeat=6):
        rows = [event(i, v, 10 + i % 2) for i, v in enumerate(pattern)]
        for n in (1, 3, 6):
            begin = (len(rows) - n) // 2
            wanted = rows[begin : begin + n]
            bins, p = m.histogram(wanted), m.profile(wanted)
            targets = {
                "no_stamp": (bins, p, None),
                "stamp": (bins, p, wanted[-1].offset),
            }
            got = m.find(rows, n, begin, targets)
            assert got["stamp"]["matches"] == [0]
            assert got["no_stamp"]["matches"] == [
                i - begin
                for i in range(len(rows) - n + 1)
                if m.histogram(rows[i : i + n]) == bins
                and m.profile(rows[i : i + n]) == p
            ]


def test_replace_slow_request_does_not_disappear_in_equal_counts():
    a, b = event(1, ms=190), event(2, ms=190)
    stats = m.stats([a], [b])
    assert stats["slow"] == 1 and stats["changed_slow"] == 2
    with pytest.raises(ValueError):
        m.find([a], 2, 0, {})


def test_original_reports():
    d = m.check()
    assert d["trials"] == 2268
    assert [d["reports"][a]["matches"] for a in "ABC"] == [[0], [-5], [-1, 0, 1]]
    b = d["reports"]["B"]["candidates"][0]
    assert b["changed_slow"] == b["changed_errors"] == b["changed_refused"] == 0
    assert b["ad_refused"] == 269 and b["p"] == [7, 59, 126]
    assert {
        v["ad_refused"] for k, v in d["variants"].items() if not k.endswith("_nominal")
    } == {268}
