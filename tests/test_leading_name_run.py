"""R409. A repeated pass retains its own ordering and cannot fill original gaps."""

import pytest

from scripts import leading_name_run as r


def example():
    jobs = r.t.schedule(["x"], r.t.SEED)
    plan = {
        "groups": {"x": {}},
        "stages": {
            s: {"names": ["a"], "jobs": jobs, "seal": s} for s in ["one", "two"]
        },
    }
    records = {
        j: {"time": 1, "issue": "events", "usage": None, "marks": None} for j in jobs
    }
    return plan, {
        "stage": "one",
        "input": r.t.DIGEST,
        "part": {"jobs": jobs, "seal": "one", "records": records},
    }


def test_all_invalid():
    p, d = example()
    v, usage = r.decode(p, d, "one")
    assert v == {"x": dict.fromkeys("OFUV")}
    assert usage["total"] == 4 and not usage["valid"]


def test_pass_order_and_label():
    p, d = example()
    with pytest.raises(ValueError):
        r.decode(p, d, "two")
    d["stage"] = "two"
    with pytest.raises(ValueError):
        r.decode(p, d, "two")
