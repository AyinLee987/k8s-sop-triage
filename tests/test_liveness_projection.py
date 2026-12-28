"""Withhold comparisons across incomplete or unbound liveness snapshots."""

import csv
import json

import pytest

from scripts import liveness_projection as lp


def recorded():
    with lp.PAPER.open(encoding="utf8", newline="") as f:
        return list(csv.DictReader(f))


def simulated():
    rows = []
    for i in range(3):
        for r in recorded():
            for k in (*lp.TIMING, "wall_ms"):
                r[k] = str(int(r[k]) + 60000 * i)
            for k in ("count", "inf", "success", "le"):
                r[k] = str(int(r[k]) + 4 * i)
            r["total"] = str(float(r["total"]) + 0.012 * i)
            rows.append(dict(r, sample=str(i + 1)))
    return rows


def test_first_capture_not_a_window():
    a = lp.verify(recorded())
    assert a[0] == {"status": "incomplete", "pages": 1, "comparison": "withheld"}
    assert [(v["cumulative_count"], v["cumulative_above_100ms"]) for v in a[1:]] == [
        (2, 1),
        (8, 0),
    ]
    assert lp.verify(simulated()[:4])[0]["comparison"] == "withheld"


def test_clean_control_and_slow_reference():
    rows = simulated()
    report = lp.verify(rows)
    assert [v["mean_ms"] for v in report if "interval" in v] == [3] * 4
    for i in (2, 4):
        rows[i]["total"] = str(float(rows[i]["total"]) + 0.2)
        rows[i]["le"] = str(int(rows[i]["le"]) - 1)
    assert lp.verify(rows)[2]["compare"] == "unstable_reference"
    rows[4]["failed"] = "1"
    report = lp.verify(rows)
    assert report[1]["reason"] == "failed"
    assert report[2]["compare"] == "unstable_reference"


@pytest.mark.parametrize(
    "field",
    [
        "node",
        "epoch",
        "cid",
        "uid",
        "sample",
        "read_start",
        "wall_ms",
        "count",
        "restarts",
        "route",
    ],
)
def test_cannot_splice_one_row(field):
    rows = simulated()
    rows[3][field] = "f" * 24 if field in ("node", "epoch", "uid", "cid") else "0"
    with pytest.raises(ValueError):
        lp.verify(rows)


def test_unordered_mixed_or_incomplete():
    x = simulated()
    for seq in ([], x[:3], x[:2] * 3, x[::-1], x + x):
        with pytest.raises(ValueError):
            lp.verify(seq)


def test_no_hinting_at_a_later_file(tmp_path):
    (tmp_path / "snapshot-2.json").write_text(json.dumps({}), encoding="utf-8")
    with pytest.raises(ValueError, match="unbroken"):
        list(lp.convert(tmp_path))
