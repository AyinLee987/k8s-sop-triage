"""Counterexamples to unique HTTP attribution, with deterministic local times."""

from copy import deepcopy

import pytest

from experiments.business import cart_delay as timing


def sample(get=0, add=0, empty=0, r=0, w=0):
    read = [get * 1000, r * 1000, 0]
    insert = [add * 1000, r * 1000, w * 1000]
    clear = [empty * 1000, 0, w * 1000]
    return {
        "http_ms": {
            "initial": get + r,
            "add": add + r + w,
            "cart": get + r,
            "checkout": get + r + empty + w,
            "after": get + r,
        },
        "segments_us": [read, insert, read, read, clear, read],
    }


def observations():
    rows = [
        sample(),
        sample(200, 200, 200),
        sample(r=200, w=200),
        sample(200, 400, 200),
        sample(100, 100, 100, 100, 100),
        sample(r=200),
        sample(w=200),
    ]
    pairs = [{"case": f"D{i:02d}", "sample": s, "recovery": sample()} for i, s in enumerate(rows)]
    return {"orders": 21, "repeats": 1, "samples": pairs}


def test_extra_endpoint_does_not_resolve_where_the_wait_occurred():
    data = observations()
    before = deepcopy(data)
    timings = timing.summarize(data)
    assert timings["sensitivity"]["50"] == [
        {"unique": 3, "ambiguous": 4, "incompatible": 0},
        {"unique": 5, "ambiguous": 2, "incompatible": 0},
        {"unique": 7, "ambiguous": 0, "incompatible": 0},
    ]
    assert timing.compatible({"cart": 200, "checkout": 400}, 50) == ["D01", "D02", "D03", "D04"]
    view = {"cart": 200, "add": 400, "checkout": 400}
    assert timing.compatible(view, 50) == ["D02", "D03"]
    assert timing.compatible({**view, "read": 0, "write": 0}, 50) == ["D03"]
    assert timing.compatible({**view, "read": 150}, 50) == ["D02"]
    assert timing.compatible({**view, "read": 100}, 50) == []
    assert "200、400、400" in timing.report(data)
    assert data == before


def test_each_row_uses_its_own_recovery_and_reports_jitter():
    data = observations()
    data["samples"][2]["recovery"]["http_ms"]["add"] = 55
    data["samples"][1]["sample"]["http_ms"]["checkout"] = 462
    summary = timing.summarize(data)
    assert summary["medians"]["D02"]["add"] == 345
    assert summary["sensitivity"]["50"][-1]["incompatible"] == 2
    assert summary["sensitivity"]["80"][-1]["incompatible"] == 0


@pytest.mark.parametrize(
    "bad",
    [
        lambda d: d.update(orders=20),
        lambda d: d.update(repeats=True),
        lambda d: d["samples"].pop(),
        lambda d: d["samples"][0].update(case="D07"),
        lambda d: d["samples"].__setitem__(3, d["samples"][2]),
        lambda d: d["samples"][0]["recovery"]["segments_us"][1].__setitem__(2, True),
        lambda d: d["samples"][0]["sample"]["segments_us"][0].__setitem__(2, 1),
        lambda d: d["samples"][1]["sample"]["http_ms"].update(cart=199.9),
    ],
)
def test_do_not_summarize_missing_arms_or_damaged_measurements(bad):
    data = observations()
    bad(data)
    with pytest.raises(ValueError):
        timing.summarize(data)
