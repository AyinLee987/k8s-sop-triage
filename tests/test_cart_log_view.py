"""Render R426 using the registered plan and synthetic answers only."""

import json

import pytest

from scripts import cart_log_run as run
from scripts.cart_log_view import render
from tests.test_cart_log_run import dummy


def embedded(report):
    html = render(run.p.verified(), report)
    assert "default-src 'none'" in html and "src=" not in html
    assert "__DATA__" not in html and '"sha"' not in html
    return json.loads(
        html.split('type="application/json">', 1)[1].split("</script>", 1)[0]
    )


def test_snapshots_and_delayed_controls():
    data = embedded(dummy())
    assert len(data) == 12 and sum(d["late"] for d in data.values()) == 4
    for k, d in data.items():
        for i in (0, 1):
            all_rows, same = (d["lines"][arm][i] for arm in run.p.ARMS)
            assert len(all_rows) == 7 + len(same)
            assert same == [v for v in all_rows if v["请求号"] == d["call"]["请求号"]]
        if d["late"]:
            initial = data[k[:-1]]
            assert d["call"] == initial["call"]
            assert d["lines"]["all"][0] == initial["lines"]["all"][0][:-1]
            assert d["lines"]["all"][1] == initial["lines"]["all"][1]
    assert data["p049"]["simple"] == ["unknown", "inner"]
    assert data["p017d"]["simple"] == ["unknown", "outer"]


def test_priority_miss_and_deferred_are_not_errors():
    report = dummy()
    step = report["second"]
    job = next(j for j, pair in step["jobs"].items() if pair == ["p017", "same"])
    step["records"][job]["marks"] = run.p.mark(
        {
            "priority": "inner",
            "located": "unknown",
            "redis": "no",
            "record": "none",
            "evidence": "synthetic",
        }
    )
    data = embedded(report)
    item = data["p017"]
    assert item["answers"]["same"][1]["located"] == "unknown"
    path = item["audit"]["same"]
    assert path["first"] == 0
    assert not path["steps"][1]["priority_hit"]
    assert path["steps"][1]["deferred"] and path["steps"][1]["omitted"]
    assert data["p049"]["audit"]["all"]["steps"][0]["full"]


def test_no_answer_has_no_first_error_or_followup():
    report = dummy("001")
    k, arm = report["first"]["jobs"]["001"]
    item = embedded(report)[k]
    assert item["answers"][arm] == [None, None]
    assert item["audit"][arm]["first"] is None


def test_error_and_recovery_keep_the_first_snapshot(monkeypatch):
    original = run.p.mark

    def overclaim(v):
        if v["evidence"] == "synthetic" and v["located"] == "unknown":
            v = {**v, "located": "inner", "redis": "yes"}
        return original(v)

    monkeypatch.setattr(run.p, "mark", overclaim)
    item = embedded(dummy())["p049"]
    audit = item["audit"]["all"]
    assert audit["first"] == 1 and audit["recovered"] and audit["corrected"]
    assert audit["steps"][0]["errors"] == ["unsupported", "redis"]
    assert [v["redis"] for v in item["answers"]["all"]] == ["yes", "no"]


def test_plan_must_match_report():
    plan = run.p.verified()
    plan["inputs"]["p049"]["expected"] = "outer"
    with pytest.raises(ValueError):
        render(plan, dummy())
