"""R411. The two systems have different service vocabularies and separate stop rules."""

import pytest

from scripts import dispatch_reread_result as r

run = r.run


def test_reject_cross_system_answer_despite_shared_seal():
    groups = {
        "R329": {"q001": {"services": ["a"]}},
        "R386": {"t001": {"services": ["b"]}},
    }
    jobs = {"j": ["q001", "P"], "k": ["t001", "P"]}
    stage = {"names": ["a", "b"], "jobs": jobs, "seal": dict.fromkeys(jobs, "sealed")}
    records = {
        j: {
            "issue": "",
            "time": 1,
            "marks": {"service": x, "sha": "a" * 64},
            "usage": [9, 4, 3],
        }
        for j, x in zip(jobs, ["a", "b"], strict=True)
    }
    packet = {
        "input": r.h.digest(stage),
        "part": {"seal": stage["seal"], "jobs": jobs, "records": records},
    }
    plan = {
        "groups": {g: sorted(v) for g, v in groups.items()},
        "stages": {"one": stage},
    }
    data, usage = run.decode(plan, packet, "one", groups)
    assert data == {"R329": {"q001": "a"}, "R386": {"t001": "b"}}
    assert usage["valid"] == 2
    records["j"]["marks"]["service"] = "b"
    with pytest.raises(ValueError):
        run.decode(plan, packet, "one", groups)


def test_both_groups_must_advance_and_reconcile_with_usage():
    row = {"a": "a", "b": "b", "send": True, "truth": "a", "T": "a"}
    rows = {"R329": {"q": row}, "R386": {"t": row.copy()}}
    picks = {"R329": {"q": "a"}, "R386": {"t": "a"}}
    usage = {"total": 2, "valid": 2}
    assert r.report(rows, picks, usage)["advance"]
    rows["R386"]["t"]["T"] = "b"
    assert not r.report(rows, picks, usage)["advance"]
    picks["R329"]["q"] = None
    with pytest.raises(ValueError):
        r.report(rows, picks, usage)
    usage["valid"] = 1
    assert not r.report(rows, picks, usage)["advance"]
