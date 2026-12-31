from copy import deepcopy

import pytest

from scripts import rpc_lock as l


def sample():
    names = ["a", "b"]
    jobs = {"001": ["u001", "T"], "002": ["u001", "M"]}
    seal = {
        "shape": l.h.digest(l.r.s.schema(names, False)),
        "model": l.h.EXECUTOR,
        "effort": "high",
        "sign": "fixture",
    }
    records = {
        "001": {
            "usage": [30, 1, 2],
            "marks": {"dispatch": "hold", "service": "b", "sha": "a" * 64},
            "issue": "",
        },
        "002": {"usage": None, "marks": None, "issue": "timeout"},
    }
    return (
        {
            "part": {
                "seal": deepcopy(seal),
                "jobs": deepcopy(jobs),
                "records": records,
            },
            "seconds": {"001": 10, "002": 30},
        },
        jobs,
        seal,
        names,
    )


def test_json_keys_round_trip_and_missing_tickets_not_reissued():
    rows = l.read(*sample())
    assert rows["u001", "M"] is None
    assert rows["u001", "T"]["service"] == "b"
    assert {
        a for k, a in l.r.jobs([k for k, v in rows.items() if v], True).values()
    } == {"TP", "TL"}


@pytest.mark.parametrize(
    "kind", ["order", "seconds", "service", "seal", "usage", "evidence"]
)
def test_reject_invalid_stage(kind):
    data, jobs, seal, names = sample()
    row = data["part"]["records"]["001"]
    if kind == "seconds":
        data["seconds"]["002"] = -1
    if kind == "service":
        row["marks"]["service"] = "unknown"
    if kind == "seal":
        seal["effort"] = "low"
    if kind == "order":
        jobs["001"][0] = "other"
    if kind == "usage":
        row["usage"] = [1, 0, 2]
    if kind == "evidence":
        row["marks"]["evidence"] = "not for publication"
    with pytest.raises(ValueError):
        l.read(data, jobs, seal, names)


def test_excess_budget_interrupts_followup(tmp_path):
    item, *_ = sample()
    records = item["part"]["records"]
    del records["002"]
    l.r.check_budget(item, tmp_path)
    records["001"]["usage"] = [1300001, 0, 0]
    with pytest.raises(ValueError):
        l.r.check_budget(item, tmp_path)


def test_private_initial_prompts_are_recreatable():
    plan = l.verified()
    assert len(plan["names"]) == 16 and len(plan["jobs"]) == 60
    assert all(row["emitter"] in plan["names"] for row in plan["rules"].values())
