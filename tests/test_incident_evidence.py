import json

import pytest

from scripts import incident_evidence as c


def page():
    return {
        "entities": ["one", "two"],
        "tags": ["svc"],
        "metrics": 4,
        "spans": 5,
        "traced": ["three", "svc"],
        "edges": [["three", "svc"]],
    }


def test_exact_candidates_separate_multiple_endpoints():
    x = c.rate(["three"], page(), ["three", "one", "missing"], True)
    assert x["alert_any"] and not x["alert_all"]
    assert x["metrics_any"] and not x["metrics_all"]
    assert x["candidates_any"] and not x["candidates_all"]
    assert x["trace_added"] == 0 and x["ready"] and not x["same_any"]
    assert not c.rate([], page(), ["One"], True)["ready"]
    assert not c.rate([], page(), [], True)["candidates_all"]


@pytest.mark.parametrize("field,value", [("metrics", 0), ("spans", 0), ("traced", [])])
def test_require_both(field, value):
    p = page()
    p[field] = value
    x = c.rate([], p, ["one"], True)
    assert x["metrics_any"] and not x["ready"]


def test_no_label_or_page():
    assert not c.rate(["one"], None, ["one"], True)["ready"]
    assert not c.rate([], page(), ["one"], False)["ready"]


def test_group_not_assumed_to_be_redis_name():
    incident = "F0-redisUnavailable.synth"
    gt = {
        "incident_id": incident,
        "case_id": incident,
        "root_cause_entities": ["one"],
        "root_cause_types": ["redisUnavailable"],
        "raw_ground_truth": json.dumps(
            {"reasoning": {"steps": [{"observability": [{}, {}]}]}}
        ),
    }
    record = {
        "alert": [],
        "files": {"metrics.parquet": "x", "traces.parquet": "y"},
        "pages": {"trigger": page()},
        "windows": {"trigger": [10, 100]},
    }
    x = c.examine(record, gt, incident, "redis", "trigger")
    assert x["ready"] and x["values"]["checkpoints"] == 2
    assert not x["values"]["target_redis_name"]
    with pytest.raises(ValueError):
        c.examine(record, gt, "not-matched", "redis", "trigger")


def test_frozen_coverage():
    obj = c.verified()
    t = obj["windows"]["trigger"]
    assert not t["advance"] and t["redis"]["ready"] == 1 and t["other"]["ready"] == 8
    assert t["all"]["steps"] == 37 and t["all"]["checkpoints"] == 85
    assert obj["windows"]["full"]["all"]["ready"] == 9
