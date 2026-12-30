"""Check the per-pod physical bound separately from a particular read sequence."""

from itertools import product

import pytest

from scripts import incident_remainder as r


def small():
    return {
        "resources": {
            "pods": [
                {
                    "metadata": {"name": "x"},
                    "spec": {"containers": [{"name": "a"}, {"name": "b"}]},
                },
                {"metadata": {"name": "y"}, "spec": {"containers": [{"name": "c"}]}},
            ]
        },
        "logs": {"x a": "啊\nunique\nsame\n", "x b": "same", "y c": "same"},
    }


def test_position_before_filter_and_duplicate_lines():
    x = r.Capacity(small())
    assert len(x.position) == 5
    assert x.cost["x a", 1] == 4
    assert x.lower(set(x.position)) == 2
    missing = {("x a", 3), ("x b", 1)}
    assert x.evaluate([], missing) == [2, 32, 1, 1, "attained"]
    assert x.evaluate([], set()) == [0, 32, 0, 0, "attained"]
    assert x.lower({("x b", 1), ("y c", 1)}) == 2


def test_lower_bound_includes_free_final_newline(monkeypatch):
    monkeypatch.setattr(r.pages, "LIMIT_BYTES", 6)
    x = r.Capacity(small())
    assert x.lower({("x a", 2)}) == 1
    for command, skip, take, include in product(
        ["logs x", "logs x a", "logs x b", "logs y"],
        [-4, 0, 1, 2],
        [0, 1, 2, 10],
        ["", "same", "啊"],
    ):
        args = {"command": command, "skip": skip, "take": take, "include": include}
        ok, body, _ = r.pages.describe(x.source, args)
        if ok:
            _, given, _ = r.coverage._read(
                x.source, {"arguments": args, "issued": 1, "ok": True}, body, None
            )
            assert x.lower(given) <= 1


def test_closed_reader_rejects_an_invalid_witness():
    x = r.Capacity(small())
    target = {("y c", 1)}
    closed = [{"tool": "inspect", "ms": r.reader.REPORT_MS + 1}]
    with pytest.raises(ValueError):
        x.continue_reads(closed, target, list(x.suffix(target)))


def test_loss_is_specific_to_the_coverage_target():
    data = r.check()
    assert all(
        v["first_impossible"] is None
        for k, g in data.items()
        if k != "M"
        for v in g.values()
    )
    m = data["M"]
    assert m["path"]["first_impossible"] is None
    assert m["path"]["prefixes"][-1] == [0, 0, 0, 0, "attained"]
    for key, first, minimum in (("all", 10, 6), ("without_load", 14, 4)):
        v = m[key]
        assert v["first_impossible"] == first == v["last_feasible"] + 1
        assert v["edits"][str(first)]["attempts"]["1"]["omit"][-1] == "attained"
        end = v["edits"]["32"]
        assert end["required_at_least"] == minimum
        assert end["attempts"]["1"]["omit"][-1] == "lost"
        assert end["attempts"][str(minimum)]["omit"][-1] == "attained"
        assert end["attempts"][str(minimum)]["replace"][-1] == "lost"
    for groups in data.values():
        for target in groups.values():
            for n, (_, remaining, lo, hi, code) in enumerate(target["prefixes"]):
                assert remaining == 32 - n and lo <= hi
                assert (code == "attained" and remaining >= hi) or (
                    code == "lost" and remaining < lo
                )
