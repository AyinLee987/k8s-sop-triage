from collections import Counter
from copy import deepcopy
from itertools import combinations

import pytest

from scripts import queue_score as score
from scripts import queue_view as view

s = score.s


def fake(task, answers):
    rows = {}
    for j, key in task.jobs.items():
        mark = task.decode(j, answers[tuple(key)])
        rows[j] = {"marks": mark, "usage": [100, 12, 30], "issue": ""}
    return {"jobs": task.jobs, "seal": task.seal(), "records": rows}


def experiment(tmp_path, monkeypatch):
    pages = {
        f"q{i:03d}": {
            "services": ["svc-a", "svc-b"],
            "metrics": [{"name": "svc-a_cpu", "score": i + 1}],
            "trace": [{"service": "svc-b"}],
            "samples": [600, 600 if i < 29 else 243],
        }
        for i in range(36)
    }
    truth = {
        k: {"service": "svc-b" if i % 2 else "svc-a", "fault": "cpu"}
        for i, k in enumerate(pages)
    }
    monkeypatch.setattr(s, "PAGES", tmp_path / "data.json")
    s.h.put(s.PAGES, {"truth_digest": s.h.digest(truth)})
    raw = {
        (k,): {
            "service": "svc-a",
            "dispatch": "send",
            "priority": i,
            "read": "yes",
            "evidence": "private note",
        }
        for i, k in enumerate(pages)
    }
    first = fake(s.stage(pages), raw)
    next_step = s.stage(pages, raw)
    last = fake(
        next_step,
        {
            (k, t): {
                "service": "svc-a" if t == "plain" else "svc-b",
                "dispatch": "hold",
                "evidence": "private note",
            }
            for k in pages
            for t in s.BRANCHES
        },
    )
    _, chosen = s.selection(pages, first)
    plan = {
        "input": s.INPUT,
        "first": first,
        "order": deepcopy(next_step.jobs),
        "continuation": next_step.seal(),
        "policies": chosen,
    }
    return pages, plan, last, truth


def test_pairing(tmp_path, monkeypatch):
    pages, plan, last, truth = experiment(tmp_path, monkeypatch)
    results = score.build(pages, plan, last, truth)
    assert results["diagnostics"]["complete_windows"]["n"] == 29
    assert results["score"]["totals"]["extra"]["vs_plain"]["loss"] == 18
    assert results["score"]["totals"]["priority"]["hits"] == 18
    model = view.project(pages, results["score"])
    assert model["cases"]["q000"]["plain"] == "svc-a"
    assert len(model["policies"]) == 3
    assert "private note" not in view.render(model)
    assert "</script><a>" not in view.render({"unsafe": "</script><a>"})
    results["score"]["totals"]["priority"]["hits"] += 1
    with pytest.raises(ValueError):
        view.project(pages, results["score"])


@pytest.mark.parametrize(
    "key", ["truth", "label", "first", "order", "chosen", "model", "shape", "orphan"]
)
def test_mixing_tasks_rejected(tmp_path, monkeypatch, key):
    pages, plan, last, truth = experiment(tmp_path, monkeypatch)
    if key == "truth":
        truth["q004"]["service"] = "svc-b"
    elif key == "label":
        plan["input"] = "not frozen"
    elif key == "first":
        plan["first"]["records"]["001"]["marks"]["dispatch"] = "invalid"
    elif key == "order":
        plan["order"].pop("003")
    elif key == "chosen":
        plan["policies"]["gap"].reverse()
    elif key == "model":
        last["seal"]["model"] = "other"
    elif key == "shape":
        last["seal"]["shape"] = "wrong"
    elif key == "orphan":
        last["records"].pop("010")
    with pytest.raises(ValueError):
        score.build(pages, plan, last, truth)


@pytest.mark.parametrize("budget", range(9))
def test_lottery_counts(budget):
    weights = [1, 1, 1, -1, -1, 0, 0, 0]
    expected = Counter(map(sum, combinations(weights, budget)))
    assert {x: int(n) for x, n in score.random_counts(3, 2, 3, budget)} == expected


def test_template_offline():
    html = view.TEMPLATE.read_text("utf8")
    assert html.count(view.TOKEN) == 1
    assert all(
        x not in html for x in ("https://", "http://", "fetch(", ".innerHTML", "eval(")
    )
    for field in (
        "outcome",
        "picked",
        "ticket",
        "blind",
        "evidence",
        "membership",
        "reference",
    ):
        assert f'id="{field}"' in html


def test_real_queue_paired_and_frozen():
    obj = score.verified()
    r = obj["score"]
    assert r["out_of_pool"] == []
    assert all(r["decision"].values())
    t = r["totals"]
    assert {k: v["hits"] for k, v in t.items()} == {
        "baro": 13,
        "trace": 34,
        "first": 63,
        "plain": 61,
        "extra": 85,
        "priority": 71,
        "gap": 66,
        "disagree": 66,
        "free": 80,
    }
    assert all(v["n"] == 90 and v["missing"] == 0 for v in t.values())
    assert r["random"]["expected_hits"] == [69, 1]
    assert obj["diagnostics"]["probability_at_least_priority"] == pytest.approx(
        0.23529063217619092
    )
    assert obj["diagnostics"]["complete_windows"]["methods"]["priority"] == {
        "hits": 70,
        "selected": 30,
    }
    assert t["extra"]["vs_plain"]["gain"] == 25 and t["extra"]["vs_plain"]["loss"] == 1
    assert (
        t["priority"]["vs_plain"]["gain"] == 10
        and t["priority"]["vs_plain"]["loss"] == 0
    )
    assert t["priority"]["vs_first"]["loss"] == 2
    assert t["extra"]["conditional"]["send"]["extra_only_fix"] == 5
    assert t["extra"]["conditional"]["hold"]["extra_only_fix"] == 18
    assert t["priority"]["conditional"]["send"]["n"] == 0
    assert t["free"]["selected"] == 66
    assert t["first"]["send"] == {"n": 39, "hits": 34}
    assert len(r["groups"]["pair"]) == 30
    assert all(g["n"] == 3 for g in r["groups"]["pair"])
    mistaken = [
        k
        for k, v in r["cases"].items()
        if v["first"]["dispatch"] == "send" and not v["hits"]["first"]
    ]
    assert mistaken == ["q030", "q032", "q047", "q056", "q075"]
    for k in mistaken:
        row = r["cases"][k]
        assert row["first"]["service"] == "redis"
        assert row["extra"] == {"service": "currencyservice", "dispatch": "send"}
        assert row["hits"]["extra"] and not row["hits"]["plain"]


def test_rendered_tickets_match_published_records():
    data = view.frames()
    assert len(data["cases"]) == 90
    assert view.PAGE.read_text("utf8") == view.render(data)
    assert all(len(policy["selected"]) == 30 for policy in data["policies"])
    for key in ("q001", "q026", "q027"):
        row = data["cases"][key]
        assert row["extra"] != row["truth"]
        assert (
            row["truth"]
            in s.schema(s.inputs()[key]["services"], False)["properties"]["service"][
                "enum"
            ]
        )
