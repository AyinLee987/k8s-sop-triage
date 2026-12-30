"""Preserve a failed attempt and verify the denominator on a distinct successful subset."""

import json
from copy import deepcopy

import pytest

from scripts import probe_success as p


def pair(*, success=5, unknown=0, failed=1, slow=4):
    def snapshot(n, u, f, z):
        base = {"pod": "name", "uid": "uid", "container": "server"}
        sample = {
            **base,
            "namespace": "boutique",
            "epoch": "15",
            "count": n + u,
            "inf": n + u,
            "le": n + u - z,
            "total": 0.2 * z,
            "success": n,
            "unknown": u,
            "failed": f,
        }
        return {
            "node": "node",
            "rows": [
                {
                    **base,
                    "service": "recommendationservice",
                    "restarts": 0,
                    "cid": "id",
                    "mode": "grpc",
                    "sample": sample,
                }
            ],
        }

    a = snapshot(10, 0, 1, 0)
    b = snapshot(10 + success, unknown, failed + 1, slow)
    rows = p.window.compare(a, b)
    return {"start": {"data": a}, "end": {"data": b}, "projection": rows}, rows[0]


def test_a_failure_does_not_join_the_successful_denominator():
    raw, row = pair()
    orig = deepcopy(raw)
    assert p.count(raw, row) == {
        "success": 5,
        "failed": 1,
        "unknown": 0,
        "count": 5,
        "le": 1,
        "inf": 5,
        "slow": 4,
    }
    assert raw == orig and row["slow"] is None and row["status"] == "failed"
    for slow in (0, 5):
        clean, shown = pair(slow=slow, failed=0)
        assert p.count(clean, shown)["slow"] == shown["slow"] == slow


@pytest.mark.parametrize("kwargs", [{"unknown": 1}, {"success": 3, "slow": 2}])
def test_hidden_short_or_unknown_with_failures_are_rejected(kwargs):
    raw, row = pair(**kwargs)
    assert row["status"] == "failed"
    with pytest.raises(ValueError):
        p.count(raw, row)


@pytest.mark.parametrize(
    "field", ["uid", "cid", "restarts", "epoch", "inf", "count", "success", "le"]
)
def test_changed_identity_or_bad_interval_cannot_recover_a_value(field):
    raw, row = pair()
    x = raw["end"]["data"]["rows"][0]
    target = x if field in ("uid", "cid", "restarts") else x["sample"]
    target[field] = "different" if isinstance(target[field], str) else target[field] + 1
    if field == "le":
        target[field] = target["count"] + 1
    with pytest.raises(ValueError):
        p.count(raw, row)


def test_consistent_hidden_bucket_change_is_only_detected_by_the_raw_seal():
    raw, row = pair()
    seal = p.h.digest(raw)
    assert p.restored(raw, row, seal)["slow"] == 4
    raw["end"]["data"]["rows"][0]["sample"]["le"] += 1
    assert p.count(raw, row)["slow"] == 3
    with pytest.raises(ValueError):
        p.restored(raw, row, seal)


def test_only_the_registered_measurement_and_legend_can_change():
    meta = p.fixed()
    x = meta["recovered"]
    original = p.prior.load_inputs()["observations"][p.CASE]["probe"]
    paper = {
        "probe": original,
        "ticket": p.q.hp.PROD_FRAME_V3 + p.q.hp.FORMAT_V4,
        "answer": "原稿",
    }
    stage = p.reviews(paper, meta)
    assert stage.jobs == meta["schedule"] and len(stage.jobs) == 24
    assert len(set(stage.prompts.values())) == 4
    changed = f"E{x['index']:02}"
    assert x["counter"] == {
        "success": 34,
        "failed": 1,
        "unknown": 0,
        "count": 34,
        "le": 0,
        "inf": 34,
        "slow": 34,
    }
    base = p.q.prompt(paper, "C")
    for j, (arm, _) in stage.jobs.items():
        payload = json.loads(stage.prompts[j].removeprefix(p.q.REQUEST))
        measured = payload["附表"]["rows"][changed]
        assert measured["status"] == "failed" and measured["failed"] == 1
        if arm in ("D", "F"):
            assert measured["成功中超过100ms次数"] == 34
            measured["成功中超过100ms次数"] = None
        if arm in ("E", "F"):
            assert payload["附表"]["说明"] == p.q.LEGEND + p.NOTE
            payload["附表"]["说明"] = p.q.LEGEND
        assert payload == json.loads(base.removeprefix(p.q.REQUEST))
    assert original["rows"][x["index"] - 1]["slow"] is None
    assert p.variant(paper, x, "C") == base
    answers = {tuple(key): "待判" for key in stage.jobs.values()}
    answers["original", 1] = "原稿"
    grade = p.grades(answers)
    assert len(grade.jobs) == 50
    assert set(map(tuple, grade.jobs.values())) == {
        (*key, i) for key in answers for i in (1, 2)
    }
    assert not any(p.NOTE in v or p.q.LEGEND in v for v in grade.prompts.values())
