"""Guard the denominator, role of controls and identity of the evidence being checked."""

import drift_median_cases as bench


def test_all_frozen_cases_and_labels_are_intact():
    rows = list(bench.cases())
    assert len(rows) == 20 and sum(r["error"] for r in rows) == 10
    assert {r["field"] for r in rows if r["error"]} == {"cause", "explains"}
    out = bench.evaluate()
    assert len(out["cases"]) == 20
    assert out["totals"]["previous"] == {"miss": 10, "quiet": 10}
    assert sum(out["totals"]["candidate"].values()) == 20


def test_mistakes_in_location_or_computation_are_failures():
    row = next(bench.cases())
    expected = {"median_ms": row["median"], "field": "root_causes.0." + row["field"]}
    assert bench._score(row, expected) == "exact"
    assert bench._score(row, {**expected, "field": "root_causes.1." + row["field"]}) == "wrong"
    assert bench._score(row, {**expected, "median_ms": row["median"] + 1}) == "wrong"
    assert bench._score(row, None) == "miss"
    control = next(r for r in bench.cases() if not r["error"])
    assert bench._score(control, None) == "quiet"
    assert bench._score(control, expected) == "false_alarm"
