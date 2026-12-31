"""R411. Preserve each site's observations and give the model no previous answer."""

import json

import pytest

from scripts import dispatch_reread as s


def page():
    return {
        "services": ["a", "b"],
        "metrics": [],
        "samples": [600, 600],
        "trace": [{"service": "a"}],
        "truth": "forbidden",
        "first": "forbidden",
    }


def test_frozen_view_removes_all_registrations():
    p = page()
    for batch, site in (("R329", "商店"), ("R386", "购票")):
        text = s.prompt(batch, p)
        assert site in text
        assert all(
            word not in text
            for word in ["首次登记", "dispatch", "priority", "forbidden"]
        )
        assert json.loads(text.splitlines()[-1]) == {
            "工单": {key: p[key] for key in ("services", "metrics", "samples")},
            "回包": p["trace"],
        }
    p["trace"][0]["operation"] = "re2ob_hidden"
    with pytest.raises(ValueError):
        s.prompt("R329", p)


def test_disjoint_sites_receive_separate_allowed_services():
    p = page()
    b = page()
    b["services"] = ["c", "d"]
    b["trace"] = [{"service": "c"}]
    groups = {"R329": {"q001": p}, "R386": {"t001": b}}
    plan, tasks = s.build(groups, 1)
    assert len(tasks) == 2
    for j, (k, a) in plan["jobs"].items():
        assert a == "P"
        task = tasks[j]
        assert (
            task.schema["properties"]["service"]["enum"]
            == groups["R329" if k.startswith("q") else "R386"][k]["services"]
        )
        assert task.seal() == plan["seal"][j]


def test_historical_sets_and_repeats():
    plan, tasks = s.verified(), s.prepare()[1]
    assert [len(v) for v in plan["groups"].values()] == [25, 5]
    assert plan["stages"]["one"]["jobs"] != plan["stages"]["two"]["jobs"]

    def by_case(stage):
        return {
            item[0]: tasks[stage][j].prompts[j]
            for j, item in plan["stages"][stage]["jobs"].items()
        }

    assert by_case("one") == by_case("two")
