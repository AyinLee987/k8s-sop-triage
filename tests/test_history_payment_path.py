from pathlib import Path

import pytest

from scripts import history_payment_path as p


@pytest.mark.parametrize(
    "edges,n",
    [
        ([[(0, 1)], [(0, 0)]], 1),
        ([[(2, 0)], [(0, 0)]], 1),
        ([[(0, 0), (1, 1)], [(0, 0)], [], [(2, 2)]], 3),
        ([], 0),
    ],
)
def test_distinct(edges, n):
    assert p.coverage(edges) == n


def test_boundaries_and_missing():
    q = [(0, None)]
    z = [(199 * p.MS + i, None) for i in [-p.MS - 1, -p.MS, 0, p.MS, p.MS + 1]]
    assert p.pairs(q, z, [199], 1) == [[(0, 1), (0, 2), (0, 3)]]
    assert p.pairs(q, z, [199], 0) == [[(0, 2)]]
    assert p.pairs(q, [], [199], 10) == [[]]


def test_open_interval():
    def r(t):
        return t, {"call": 1, "line": 1, "visible_from": 2}

    z = 199 * p.MS
    hits = p.gaps([r(0)], [r(z)], [r(0), r(1), r(z)], {1: 3})["1"]["matches"]
    assert len(hits) == 1 and hits[0]["fx_inside"] == 1


def test_archive():
    rows = p.report()
    assert rows == p.h.get(
        Path(__file__).resolve().parents[1] / "docs" / "HOLMES_PAYMENT_PATH.json"
    )
    assert [r["payment"] for r in rows] == [[1], [1], [1], [], [], [2]]
    assert [r["tag"][0] for r in rows] == [3, 4, 3, 3, 2, 4]
    assert [r["slot"] for r in rows if r["runtime"]] == ["FL10-r1"]
    assert sum(r["fx_repeat_included"] for r in rows) == 363
    assert sum(r["charge_terms"] for r in rows) == 0
    assert rows[-1]["gaps"]["1"]["distinct"] == 4
