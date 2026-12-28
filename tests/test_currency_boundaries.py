import copy
from collections import Counter

import pytest

from experiments.business import currency_boundaries as b


@pytest.fixture(scope="module")
def measured():
    return b.evaluate(b.load())


def test_calibration_and_formal_schedule(measured):
    cal, rows = measured
    assert set(cal) == {"control", "observed"}
    assert all(0 < k["median"] <= k["max"] <= 40 for k in cal.values())
    assert all(not row["defects"] for row in rows)
    counts = Counter((r["assignment"]["mode"], r["assignment"]["method"]) for r in rows)
    assert len(counts) == 22 and set(counts.values()) == {3}


@pytest.mark.parametrize(
    ("view", "unique"), list(zip(b.VIEWS, (12, 18, 30, 30, 66), strict=True))
)
def test_observed_uniqueness(measured, view, unique):
    for method in b.METHODS:
        chosen = [r for r in measured[1] if r["assignment"]["method"] == method]
        stats = b.metrics(chosen, view)
        assert stats["unique"] == unique // 2
        assert stats["retained"] == stats["n"] == 33 and not stats["wrong"]


@pytest.mark.parametrize("truth", b.SETS)
def test_combinations_not_on_schedule(truth):
    values = {
        k: 160 * sum(r in truth for r in b.REGIONS[i:]) for i, k in enumerate(b.ORDER)
    }
    for view in b.VIEWS:
        assert truth in b.compatible({k: values[k] for k in view}, view)
    assert b.compatible(values, b.ORDER) == [truth]


def test_offsets_do_not_change_duration_features():
    r = b.load()["observed"]["rows"][-1]["measurements"]["AX"]
    clone = copy.deepcopy(r)
    for i, seq in enumerate(
        [clone["client"], clone["server"], *(tap["stamps"] for tap in clone["taps"])], 1
    ):
        seq[:] = [t + 432100 * i for t in seq]
    assert b.durations(clone) == b.durations(r)


def test_equal_strength_does_not_set_number_of_locations(measured):
    for mode in ("long", "double"):
        for row in measured[1]:
            if row["assignment"]["mode"] != mode:
                continue
            assert 300 < row["values"]["AX"]["A"] < 350
            assert row["decisions"]["ANFDO"] == [b.TRUTH[mode]]
            assert len(row["decisions"]["ADO"]) == 7


def test_clock_tolerance_gray_and_missing():
    good = {"A": 110, "N": 112, "F": 10, "D": 3, "O": 2}
    assert b.compatible(good, b.ORDER) == [("between",)]
    for x in (109, 165, None, True, -1, float("inf")):
        assert b.compatible({**good, "A": x}, b.ORDER) == []
    assert b.compatible({"A": 100, "O": 0}, "AO")
    with pytest.raises(ValueError):
        b.compatible(good, "NO")


@pytest.mark.parametrize(
    "issue",
    ["retry", "missing", "changed", "rebind", "flow", "short", "broken_block", "late"],
)
def test_delivery_failures_keep_denominator(issue):
    raw = b.load()
    item = next(
        x
        for x in raw["observed"]["rows"]
        if x["mode"] == ("block" if issue == "broken_block" else "double")
    )
    r = item["measurements"]["AX"]
    if issue == "retry":
        r["taps"][0]["stream"] += 2
    elif issue == "missing":
        r["taps"].pop()
    elif issue == "changed":
        r["taps"][1]["stream"] += 1
    elif issue == "rebind":
        r["id"] = "other"
    elif issue == "flow":
        r["taps"][1]["stamps"][0] = 0
    elif issue == "short":
        r["middle"]["up"] = []
    elif issue == "broken_block":
        r["blocked"] = []
    else:
        r["released"] = None
    rows = b.evaluate(raw)[1]
    stats = b.metrics(rows, b.ORDER)
    assert stats["n"] == 66 and stats["defect"] == 1 and stats["unique"] == 65


def test_disturbed_control_replica_and_x_disagreement():
    fast = dict.fromkeys(b.ORDER, 0)
    values = dict.fromkeys(b.EDGES, fast)
    assert b.decide(values, b.ORDER) == [()]
    for k in ("AY", "AX"):
        assert b.decide({**values, k: fast | {"A": 160}}, b.ORDER) == []


def test_failed_collection_must_stay_partial():
    raw = b.load()
    raw["control"]["failure"] = "broken"
    with pytest.raises(ValueError, match="broken"):
        b.evaluate(raw)


def test_all_measurements_for_one_edge_missing_only_invalidates_its_batch():
    raw = b.load()
    del raw["observed"]["rows"][20]["measurements"]["AX"]
    rows = b.evaluate(raw)[1]
    assert b.metrics(rows, "ANFDO")["defect"] == 1


def test_interval_rule_is_not_an_arbitrary_delay_decomposition():
    data = {"A": 120, "N": 60, "F": 0, "D": 0, "O": 0}
    assert len(b.compatible(data, "ADO")) == 7
    assert b.compatible(data, "ANFDO") == []
    rows = [
        {
            "assignment": {"mode": "block"},
            "defects": [],
            "decisions": {"AO": [("near",), ("between",)]},
        }
    ]
    assert b.metrics(rows, "AO")["ambiguous_miss"] == 1
