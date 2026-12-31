"""R408. Only an observed service change, never a post hoc error, admits a ticket."""

import pytest

from scripts import change_review_result as r


def trial():
    a, b, c = ({"service": v} for v in "abc")
    before = dict.fromkeys("xyz", a)
    after = {"x": b, "y": a, "z": None}
    labels = {"x": c, "y": b, "z": c}
    prior = {"P": a, "J": {"service": "a", "wrong": "second"}}
    return (
        before,
        after,
        labels,
        {"x": prior, "y": prior},
        {"x": {**prior, "S": None}},
        {"total": 3, "valid": 2},
    )


def test_wrong_same_service_excluded():
    d = r.report(*trial())
    assert d["score"]["n"] == 1 and d["score"]["common"]["n"] == 0
    assert d["score"]["missing"]["S"] == ["x"]
    assert not d["score"]["passed"]


def test_silent_filter_or_bad_accounting():
    *args, replies, usage = trial()
    with pytest.raises(ValueError):
        r.report(*args, {}, usage)
    usage["valid"] = 3
    with pytest.raises(ValueError):
        r.report(*args, replies, usage)
