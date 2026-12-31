"""R407. Exact name frequency matching and invariant trace calculations."""

import json
from collections import Counter
from itertools import permutations

from scripts import operation_name as t


def rows(*names):
    return [
        [f"ts-{i}", n, [12, 1, 1, 0, 0], [10, 1, 2, 0, 0], 2.0]
        for i, n in enumerate(names)
    ]


def test_frequency_and_opaque():
    a = "find ts.trip"
    data = rows("b", a, "op_3", "c", "d", a, "z", "b")
    kind, names = t.grouping(data)
    assert kind == "find" and names == {"X": [a], "C": ["b"]}
    altered, idx = t.mask(data, [a])
    assert idx == [2, 6] and altered[1][1] == altered[5][1] != a
    assert len({v[1] for v in altered}) == len({v[1] for v in data})
    assert t.grouping(rows("op_1", a, "op_2")) == ("find", {"X": [a]})
    assert t.grouping(rows("x", "Find ts.trips", "op_7")) == (None, {})


def test_nearest_group_and_tie():
    r = "TripRepository.findAll"
    d = rows("b", r, "c", "find ts.trips", "f")
    group, names = t.grouping(d)
    assert group == "both" and names["C"] == ["b", "c"]
    assert t.grouping(rows(r, r, "b", "c")) == ("repository", {"X": [r]})
    assert t.grouping(rows("x", "b", r, "x", r, "b"))[1]["C"] == ["b"]


def test_all_eligible_without_enough_controls():
    data = {
        "services": ["ts-a"],
        "pages": {"a": {"eligible": True, "metrics": [], "samples": [600, 60]}},
    }
    info = {"a": {"eligible": True, "trace": rows("find ts.a", "x")}}
    assert not t.build(data, info)[0]["ready"]


def test_actual_materials():
    plan, task = t.prepare()
    traces = t.old.traces.verified()
    d = t.t.prefix.verified()
    assert len(plan["jobs"]) <= 231 and plan["ready"]
    expected = {
        k
        for k, p in traces.items()
        if p["eligible"]
        and any(
            r[1].startswith("find ts.") or "Repository." in r[1] for r in p["trace"]
        )
    }
    assert set(plan["groups"]) == expected
    schedules = {k: [] for k in plan["groups"]}
    for j, (k, a) in plan["jobs"].items():
        schedules[k].append(a)
        orig = t.t.prompt(d["services"], d["pages"][k], traces[k]["trace"])
        text = task.prompts[j]
        if a == "O":
            assert text == orig
            continue
        prefix, body = text.rsplit("\n", 1)
        assert prefix == orig.rsplit("\n", 1)[0]
        payload = json.loads(body)
        changed = payload["分界后累计秒数"]["60"].pop("trace")
        full = json.loads(orig.rsplit("\n", 1)[1])
        source = full["分界后累计秒数"]["60"].pop("trace")
        assert payload == full
        idx = []
        for i, (x, y) in enumerate(zip(source, changed, strict=True), 1):
            assert x[:1] + x[2:] == y[:1] + y[2:]
            if x != y:
                assert y[1].startswith("op_")
                idx.append(i)
        assert idx == plan["groups"][k]["ranks"][a]
    counts = Counter(tuple(v) for v in schedules.values())
    for chars in ("OX", "OXC"):
        tallies = [counts[p] for p in permutations(chars)]
        assert max(tallies) - min(tallies) <= 1
