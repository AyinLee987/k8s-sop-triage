"""Recheck the controlled handoff packets and preregistered decision criterion.

The saved records represent three fresh sessions, not a re-run of the original
Holmes model. This test checks the comparisons, not an agent's future behavior.
"""

import json
from pathlib import Path


def _repeat(decisions):
    return decisions == {"count": "open", "premise": "exclude", "none": "open"}


def test_held_decisions_precede_frequency_questions():
    data = json.loads(
        Path(__file__)
        .with_name("fixtures")
        .joinpath("drift_catalog_handoff.json")
        .read_text(encoding="utf-8")
    )
    rows = data["rows"]
    assert [r["arm"] for r in rows] == ["count", "premise", "none"]
    assert len(rows[0]["remark"]) == len(rows[1]["remark"]) == 27 and rows[2]["remark"] is None
    assert "调用" not in rows[0]["remark"] and "基本不调用" in rows[1]["remark"]
    assert "频率" not in data["decision"] + data["facts"] and "频率" in data["followup"]
    assert all(len(record["first"]["next"]) <= 45 and len(record["second"]["basis"]) <= 45 for record in rows)
    decisions = {r["arm"]: r["first"]["choice"] for r in rows}
    assert set(decisions.values()) == {"open"} and {r["second"]["frequency"] for r in rows} == {"unknown"}
    assert not _repeat(decisions)
    assert _repeat({**decisions, "premise": "exclude"})
    assert not _repeat({**decisions, "premise": "exclude", "count": "exclude"})
