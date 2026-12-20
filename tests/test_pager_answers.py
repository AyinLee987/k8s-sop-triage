"""Published synthetic handoffs are bound to visible prefixes and read order."""

import json
from collections import Counter
from copy import deepcopy

import pager_score as mark
import pager_session as host
import pytest


def test_sealed_decisions():
    data = json.loads(mark.FIXTURE.read_text(encoding="utf8"))
    r = mark.report(data)
    assert len(r["cases"]) == 9
    assert sum(x["turns"] for x in r["cases"].values()) == 87
    for arm, t in r["arms"].items():
        assert t["authors"] == t["long"] == t["complete"] == t["action"] == 3
        assert t["wrong"] == t["later_wrong"] == t["lost"] == t["first_error"] == t["eligible"] == 0
        assert t["strict"] == t["assisted"] == t["spurious"] == 0
        assert t["reads"] == (24 if arm == "names" else 27)
        assert t["lookup"] == (0 if arm == "names" else 3)
    all_reads = Counter()
    for k, v in data.items():
        path = host.restore(k, v)
        assert path[-2].split()[1] == path[-1].split()[1]
        assert path[-2].split()[3] == path[-1].split()[3]
        all_reads.update(x.split()[2] for x in path[:-2])
    assert all_reads == {**{p: 9 for p in ("F1", "F2", "R1", "R2", "T1", "T2", "M1", "M2")}, "P": 6}
    corrupted = deepcopy(data)
    corrupted["4917"][3]["at"] = data["4917"][2]["at"]
    with pytest.raises(ValueError):
        mark.report(corrupted)
