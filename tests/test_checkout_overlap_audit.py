import csv
from pathlib import Path

import pytest

from scripts import checkout_overlap_audit as m

MS = 10**6


def events(name, start, placed, finished, *, call=4, pod=1):
    return {
        (
            m.c._Event(
                ts * MS,
                pod,
                label,
                name,
                "s" + name,
                finished - start if i == 2 else -1,
                b"",
            ),
            0,
        ): {call: i}
        for i, (label, ts) in enumerate(
            zip(m.c._FRONT, (start, placed, finished), strict=True)
        )
    }


def test_http_still_pending_after_order():
    front = events("a", 0, 10, 80) | events("b", 20, 40, 60)
    windows, broad, pairs, paired, earlier = m.profile(front, set())
    assert len(windows) == 2 and {w.request for w in broad} == {"b"}
    assert not pairs and not paired
    assert earlier == [(10 * MS, True)]
    partial = {k: v for k, v in front.items() if k[0].time != 0}
    assert m.profile(partial, set())[-1] == [(10 * MS, False)]


def test_shared_page_and_request_boundaries():
    front = events("a", 0, 30, 50) | events("b", 20, 40, 60)
    windows, broad, pairs, paired, earlier = m.profile(front, {4})
    assert len(windows) == len(broad) == len(paired) == 2
    assert len(pairs) == 1 and not earlier
    assert m.contains(windows, 21 * MS, 30 * MS) == 2
    assert m.contains(windows, 9 * MS, 31 * MS) == 0
    assert m.contains(windows, 21 * MS, 31 * MS) == 1
    with pytest.raises(ValueError):
        m.contains(windows, 100, 99)
    assert not m.profile(front, {4}, True)[0]


@pytest.mark.parametrize("call,pod", [(3, 1), (4, 2)])
def test_cross_page_or_different_pod_not_promoted(call, pod):
    front = events("a", 0, 30, 50) | events("b", 20, 40, 60, call=call, pod=pod)
    windows, broad, pairs, paired, earlier = m.profile(front, set())
    assert len(windows) == len(broad) == 2
    assert not pairs and not paired and not earlier


def test_local_durations_and_incomplete_stream_counterexample():
    # Microseconds relative to the first order in the printed notes.
    for skew in (-500000, 0, 500000):
        local = (1216958 + skew) - (315 + skew)
        assert local - 870581 == 346062
    # A hypothetical omitted early mail for A and a third order for the last
    # receipt. B can now take the previously forbidden early receipt.
    first = (0, 315, 423848, 425686, 800000, 800500, 870581)
    second = (348760, 349117, 777848, 779533, 869951, 870333, 1217284)
    third = (900000, 901000, 905000, 906000, 1216614, 1216958, 1300000)
    for path in (first, second, third):
        assert list(path) == sorted(path)
    # A jump after order entry, unlike a constant clock offset, changes local elapsed time.
    assert 779533 < 1216614 - 347000 < 1216958 - 347000 < 870581


def test_archived_totals():
    path = Path(__file__).resolve().parents[1] / "docs" / "CHECKOUT_OVERLAP_AUDIT.csv"
    with path.open(encoding="utf8", newline="") as file:
        reader = csv.DictReader(file)
        assert tuple(reader.fieldnames) == m.COLUMNS
        rows = list(reader)
    assert len(rows) == len({r["run"] for r in rows}) == 24
    assert sum(int(r["windows"]) > 0 for r in rows) == 15
    assert [
        sum(int(r[k]) for r in rows)
        for k in (
            "windows",
            "filtered",
            "omitted",
            "wide",
            "pairs",
            "overlap",
            "earlier",
            "both_markers",
            "no_filter",
            "no_filter_overlap",
        )
    ] == [123, 116, 75, 6, 2, 4, 2, 1, 7, 0]
    assert [int(r["contains"]) for r in rows if r["contains"]] == [2, 1, 0, 0, 1]
