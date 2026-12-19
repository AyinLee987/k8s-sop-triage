"""Same complete log records, distinct per-Pod candidate evidence. No server required."""

from collections import Counter
from dataclasses import replace
from itertools import product

import pytest
from test_log_rotation_repro import _api

from monitoring.logql import pod_slow_cart as joint


@pytest.fixture(scope="module")
def inputs():
    return {(s, e): joint._snapshots(s, e) for s, e in product((False, True), repeat=2)}


def test_only_one_hidden_noncandidate_changes_each_time(inputs):
    for swap, key in ((False, "q6k"), (True, "r2x")):
        a, b = inputs[swap, False], inputs[swap, True]
        assert set(a) == set(b)
        changes = [
            (k, l, r)
            for k in a
            for l, r in zip(a[k].wire.splitlines(), b[k].wire.splitlines(), strict=True)
            if l != r
        ]
        assert len(changes) == 1
        k, left, right = changes[0]
        assert k == key and left.replace('"http.resp.took_ms":12,', '"http.resp.took_ms":1000,') == right


def test_stream_offsets_and_intervals(inputs):
    stamp = 10**18
    streams = joint._streams(inputs[False, True], stamp)
    assert len(streams) == 5
    stamps = [int(ts) for chunk in streams.values() for ts, _ in chunk]
    assert len(stamps) == 9101
    assert sum(stamp - 720 * 10**9 < t <= stamp for t in stamps) == 8184
    assert not any(stamp - 120 * 10**9 < t <= stamp for t in stamps)
    assert max(stamps) - min(stamps) < 900 * 10**9
    for rows in streams.values():
        times = [int(t) for t, _ in rows]
        assert times == sorted(set(times))


def test_source_rebinding_rejected(inputs):
    saved = inputs[False, False]
    swapped = {**saved, "r2x": saved["q6k"]}
    with pytest.raises(ValueError):
        joint._streams(swapped, 10**18)
    first = saved["q6k"]
    altered = replace(first, wire=first.wire.replace("synthetic-", "other-", 1))
    with pytest.raises(ValueError):
        joint._streams({**saved, "q6k": altered}, 10**18)


def test_exported_rows_and_ten_initial_replies(inputs):
    api = _api([])
    locked = joint.preflight._pages(api, "base")
    total = []
    for (swap, extra), snapshots in inputs.items():
        result = joint._holmes(api, snapshots, locked)
        assert result["q6k"] == {"rows": 85, "slow": 83 + swap, "proves": swap}
        assert result["r2x"] == {"rows": 79, "slow": 51 - swap, "proves": not swap}
        histogram = Counter(r.ms for snap in snapshots.values() for r in snap.requests if r.at <= 720000)
        assert sum(histogram.values()) == 8184
        assert sum(v for ms, v in histogram.items() if ms >= 180) == 423 + extra
        if extra:
            total.append(
                {k: sum(r.at <= 720000 and r.ms >= 180 for r in s.requests) for k, s in snapshots.items()}
            )
    assert total[0] == total[1] and total[0]["q6k"] == 84 and total[0]["r2x"] == 51
