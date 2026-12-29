"""Only synthetic client event fixtures. No clocks, credentials or traffic needed."""

import csv
import io
import json
from datetime import datetime, timedelta

import pytest

from experiments.business import slow_control as control
from experiments.business import slow_probe as probe
from scripts import slow_comparison as audit


def _client(step):
    start = datetime(2026, 12, 28, 18, 0) + timedelta(seconds=120 * step)

    def stamp(offset):
        return (start + timedelta(microseconds=offset)).isoformat(
            timespec="microseconds"
        ) + "Z"

    events = []
    arm = control.ORDER[step - 1]
    duration = {"A": 14, "B": 64, "C": 1014, "D": 1064}[arm]
    for i in range(24):
        t = i * 3_730_000
        events.append(
            json.dumps(
                {
                    "seq": i + 1,
                    "status": 200,
                    "start_utc": stamp(t),
                    "end_utc": stamp(t + duration * 1000),
                    "elapsed_ns": duration * 1_000_000 + 2,
                    "late_ns": 0,
                    "error": None,
                }
            )
        )
    return {
        **probe.parse("\n".join(events)),
        "stage": step,
        "arm": arm,
        "verified": True,
        "background": {"count": 211, "failed": 0, "span_ns": 83 * 10**9},
    }


def test_exact_boundary():
    rows = [_client(i + 1) for i in range(8)]
    result = control.contrasts(rows)
    assert result["pass"]
    assert result["differences_ms"][0]["B-A"] == 50
    rows[1]["median_ms"] -= 0.000001
    assert not control.contrasts(rows)["pass"]


def test_window_identity(tmp_path):
    rows = [_client(i + 1) for i in range(8)]
    for item in rows:
        i = item["stage"]
        audit.h.put(
            tmp_path / f"client-{i}.json",
            {**item, "verified": False, "background": None},
        )
        audit.h.put(tmp_path / f"stage-{i}.json", item)
    audit.h.put(tmp_path / "differences.json", control.contrasts(rows))
    assert audit.checked_stages(tmp_path, "2026-12-28T18:00:01Z") == rows
    with pytest.raises(ValueError):
        audit.checked_stages(tmp_path, "2026-12-28T18:02:30Z")
    for detailed in (False, True):
        out = io.StringIO()
        audit.table(rows, out, detailed)
        data = out.getvalue()
        assert "2026" not in data and "utc" not in data
        assert len(list(csv.DictReader(io.StringIO(data)))) == (192 if detailed else 8)


@pytest.mark.parametrize("mode", ["late", "duration", "span", "count", "status"])
def test_bad_comparison(mode):
    row = _client(1)
    if mode == "late":
        row["rows"][0]["late_ms"] = 101
    if mode == "duration":
        row["median_ms"] -= 1
    if mode == "span":
        row["background"]["span_ns"] = 30 * 10**9
    if mode == "count":
        row["background"]["count"] = -1
    if mode == "status":
        row["rows"][0]["status"] = 500
    with pytest.raises(ValueError):
        audit.verify_client(row, 0)
