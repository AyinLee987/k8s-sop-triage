"""The source of evidence varies only inside the old report."""

import json
from collections import Counter

from scripts import probe_draft_trial as t


def split(packet):
    left, text = packet["input"]["prompt"].split(t.MARK)
    body, right = text.split("\n", 1)
    return left, json.loads(body), right


def test_unmodified_decisions():
    jobs, data, sign = t.prepare()
    assert sign == "6d85607f19faba7ca3506d9415de85caf5d9ef1f59cf149fa9903f7458a05985"
    assert len(jobs) == 24
    assert Counter(v[2] for v in jobs.values()) == {"OP": 12, "PO": 12}
    assert {v[0] for v in jobs.values()} == set(range(2, 14))
    slots = list(jobs)
    for n in range(0, len(slots), 2):
        g, m = sorted(slots[n : n + 2], key=lambda k: jobs[k][1])
        i, a, menu = jobs[g]
        assert a == "G" and jobs[m] == [i, "M", menu]
        left, full, right = split(data[g])
        front, small, end = split(data[m])
        assert (left, right) == (front, end)
        assert data[m]["replies"] == data[g]["replies"]
        assert data[m]["schema"] == data[g]["schema"] == t.base.SHAPES["G"]
        assert "探针" not in t.h.encode(small) and "slow" not in t.h.encode(small)
        assert "slow" in full and set(small) == {"alpha", "beta"}
        for field in small:
            assert set(small[field]) == {"lead", "network"}
            assert {**small[field], "why": full[field]["why"]} == full[field]
        if i == 3:
            assert small["alpha"]["lead"] == "甲目录"
