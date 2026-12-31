import pytest

from scripts import cue_timing_run as r


def sample():
    plan = r.t.verified()
    answers = {
        j: {
            "usage": [7, 3, 2],
            "time": 2.5,
            "issue": "",
            "marks": {
                "pick": "unknown",
                "approve": "no",
                "wrong": "both",
                "sha": "0" * 64,
            },
        }
        for j in plan["jobs"]
    }
    return {
        "input": r.t.DIGEST,
        "part": {"jobs": plan["jobs"], "seal": plan["seal"], "records": answers},
    }


def test_missing_has_the_correct_identity():
    p = sample()
    p["part"]["records"]["001"].update(issue="events", marks=None, usage=None)
    ans, cost = r.decode(p)
    k, arm = p["part"]["jobs"]["001"]
    assert len(ans) == 12 and ans[k][arm] is None
    assert cost["valid"] == 79 and cost["tokens"] == [553, 237, 158]


def test_do_not_accept_the_older_packet():
    p = sample()
    p["input"] = r.receipts.t.DIGEST
    with pytest.raises(ValueError):
        r.decode(p)


def test_do_not_remap_schedules():
    p = sample()
    jobs = p["part"]["jobs"]
    jobs["001"], jobs["002"] = jobs["002"], jobs["001"]
    with pytest.raises(ValueError):
        r.decode(p)
