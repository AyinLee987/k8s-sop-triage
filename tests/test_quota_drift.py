import csv
import json

import pytest

from scripts import quota_drift as drift


def test_replay_uses_both_disjoint_blocks_and_every_cut():
    rows, flags = drift.diagnose(json.loads(drift.SOURCE.read_text(encoding="utf8")))
    assert flags == [
        {"stable": False, "lag10": 5, "common": [], "pass": False},
        {"stable": False, "lag10": 3, "common": [], "pass": False},
    ]
    assert len(rows) == 18
    csv_path = drift.SOURCE.with_name("QUOTA_DRIFT.csv")
    with csv_path.open(encoding="ascii", newline="") as stream:
        assert list(csv.DictReader(stream)) == [
            {k: str(v) for k, v in row.items()} for row in rows
        ]
    for k, totals in [(7, [299, 0, 330]), (31, [307, 0, 310])]:
        for arm, total in zip(("base", "service", "side"), totals, strict=True):
            data = [r for r in rows if r["block"] == k and r["arm"] == arm]
            assert len(data) == 3
            assert total == sum(
                sum(map(int, r["over20_by_batch"].split())) for r in data
            )
            for r in data:
                assert len(r["over20_by_batch"].split()) == 24
                assert (
                    sum(abs(r[f"cut{i}_us"]) >= 20000 for i in range(1, 6)) == r["over"]
                )
    assert rows[1]["over"] == rows[6]["over"] == 5


def test_lag_uses_exactly_thirteen_left_endpoints():
    starts = [i * 930000000 for i in range(24)]
    starts[-1] += 1001
    values = list(range(24))
    values[-1] = 999999
    assert drift.lag(values, starts, 9) == {"d9_us": -9, "abs9_us": 9, "slip9_us": 0}
    assert drift.lag(values, starts, 11) == {
        "d11_us": -11,
        "abs11_us": 11,
        "slip11_us": 1.001,
    }


def test_reject_partial_and_keep_threshold_equality():
    with pytest.raises(ValueError, match="short"):
        drift.halves([0] * 19, 10)
    with pytest.raises(ValueError, match="complete"):
        drift.inspect({"reader": []}, 30)
    assert drift.halves([20000] * 10 + [0] * 10, 10) == 20000
    rows = [
        {
            "period": i,
            "pod": k,
            "arm": k,
            "original_us": 20000,
            "smaller": 1,
            "over": 0,
            "flips": 0,
        }
        for i in (1, 2, 3)
        for k in ("service", "side", "base")
    ]
    assert drift.check(rows, set())["common"] == [1, 2, 3]
    rows[-1]["original_us"] = -20000
    assert drift.check(rows, set())["common"] == [1, 2]
