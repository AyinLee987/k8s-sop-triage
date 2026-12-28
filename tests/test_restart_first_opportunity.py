import csv
import json
from pathlib import Path

import pytest
from test_table_literals import table

from scripts import restart_first_opportunity as s

START = s.Fact(3, 4, "example-1", "first")
LATER = s.Fact(7, 17, "example-1", "spec")


def test_same_batch_complete_is_not_a_later_recovery():
    same = s.Fact(7, 22, "example-1", "multiple_counts")
    for rows in ([START, LATER, same], [same, START, LATER]):
        summary = s.counters(rows, 10, [4, 9])
        assert summary["first_hint"] is None and summary["prior_or_same"]
        assert not summary["later_multiple"]


def test_delayed_pod_hints_and_repeated_operations():
    hint = s.Fact(6, 1, "example-1", "status")
    before = s.counters([START, hint, LATER], 10, [7])
    assert before["lead"] == 4 and before["early"] and before["hint_issued"] == "1"
    assert before["table_issued"] == "4"
    assert s.counters([START], 10, [7])["first_hint"] is None
    complete = s.Fact(9, 19, "example-1", "multiple_counts")
    after = s.counters([START, hint, LATER, complete], 10, [7, 8])
    assert after["lead"] == 4 and after["later_multiple"] and not after["still_early"]


def test_same_service_or_only_logs_are_insufficient():
    other = s.Fact(5, 7, "example-2", "status")
    assert not s.counters([START, other], 9, [8])["early"]
    with pytest.raises(ValueError):
        s.timeline([s.Fact(5, 7, "example-2", "logs")])


def test_must_have_an_actual_tool_turn():
    assert not s.counters([START, LATER], 7, [5])["early"]
    assert not s.counters([START, LATER], 9, [4])["early"]
    assert s.counters([START, LATER], 9, [7])["early"]


def test_separate_intent_from_observed_status():
    rows = {
        "results": [{"pod": "a-1", "containers": [{"name": "app"}, {"name": "logger"}]}]
    }
    req = {
        "jq_expr": ".items[] | {pod:.metadata.name,containers:[.spec.containers[]|{name}]}"
    }
    assert list(s.jq_fields(req, rows)) == [("a-1", "spec")]
    req["jq_expr"] = req["jq_expr"].replace("spec.containers", "spec.initContainers")
    assert not list(s.jq_fields(req, rows))


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        (".spec.containers[*].image", ["first"]),
        (".status.containerStatuses[*].ready", ["first", "same_table"]),
    ],
)
def test_direct_proof_requires_more_status_values(extra, expected):
    raw = table("app-a 0 true,false", header="NAME RESTARTS OTHER")["result"]
    raw["params"]["columns"] = f"NAME:.metadata.name,RESTARTS:{s.FIRST},OTHER:{extra}"
    assert [
        kind for _, kind in s.table_fields(raw["params"], json.loads(raw["data"]))
    ] == expected


def test_pinned_actions_and_burden():
    rows = s.run()
    path = Path(__file__).resolve().parents[1] / "docs" / "RESTART_OPPORTUNITY.csv"
    with path.open(encoding="utf8", newline="") as f:
        assert list(csv.DictReader(f)) == [
            {k: str(v) if v is not None else "" for k, v in r.items()} for r in rows
        ]
    broad = [r for r in rows if r["report"] == "broad"]
    assert len(rows) == 24 and len(broad) == 10
    assert sum(r["old"] for r in broad) == 6
    assert sum(r["early"] for r in broad) == 5
    assert sum(r["old"] or r["early"] for r in broad) == 8
    assert not any(r["direct"] for r in rows)
