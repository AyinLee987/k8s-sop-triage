"""Checks for the fixed pre-test empirical latency distribution."""

import json

import pytest

from scripts import jitter_delays as j


def test_only_two_network_windows_count_and_clipping_is_explicit():
    examples = {"H01": [8, 9, 10, 908], "H04": [909, 908, 10]}
    d = j.distribution(examples)
    assert d["delays"] == [1, 1, 2, 2, 900, 900, 900]
    assert d["by_source"]["H01"]["clipped_low"] == 1
    assert d["by_source"]["H04"]["clipped_high"] == 1
    with pytest.raises(ValueError):
        j.distribution({**examples, "H02": [2]})
    with pytest.raises(ValueError):
        j.distribution({**examples, "H01": [True]})


def test_recheck_original_request_coverage_before_extracting():
    def line(k, start, path):
        t = f"2026-12-01T01:02:0{0 if start else 1}Z"
        obj = {
            "http.req.id": k,
            "http.req.method": "GET",
            "http.req.path": path,
            "timestamp": t,
            "message": j.records.START if start else j.records.END,
            "session": "dummy",
        }
        if not start:
            obj.update({"http.resp.took_ms": 567, "http.resp.status": 200})
        return t + " " + json.dumps(obj)

    text = "\n".join(
        line(k, s, path)
        for k, path in [("x", "/cart"), ("y", "/product/ABCDEFGHIJ")]
        for s in [True, False]
    )
    items, stats = j.records.pairs(text, 0, 2 * 10**18)
    page = {
        **j.records.compress(items),
        "stats": stats,
        "digest": j.records.live.checksum(text),
    }
    assert j.extract(text, 0, 2 * 10**18, page) == [567]
    for new in (
        {**page, "n": 0},
        {**page, "digest": "x"},
        {**page, "stats": {"unpaired": 1}},
    ):
        with pytest.raises(ValueError):
            j.extract(text, 0, 2 * 10**18, new)


def test_locked_delay_fixture():
    x = j.verified()
    assert (len(x), len(set(x)), x[0], j.median(x), x[-1]) == (487, 232, 424, 600, 798)
