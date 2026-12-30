"""No double-counting the same extracted assertion sent to two destinations."""

import pytest

from scripts import impact_mapping_score as s


def test_disagreement_is_not_approval():
    rows = {}
    for k, (j, r) in s.q.design("extract").items():
        latency = (
            "yes"
            if s.q.prev.labels()[j].startswith("FL04")
            else ("no" if r == 1 else "absent")
        )
        rows[k] = {"issue": "", "marks": {"latency": [latency], "failure": ["yes"]}}
    groups = {k for k, v in s.q.prev.labels().items() if v.startswith("FL09")}
    scores = s.mapped(rows, groups)
    assert len(scores["trials"][0]["switched"]) == 8
    assert scores["trials"][1]["slow"] == {"review": 8}
    assert not scores["switched"]
    rows["001"]["issue"] = "events"
    with pytest.raises(ValueError):
        s.mapped(rows, groups)


def test_keep_both_does_not_pass():
    rows = {}
    for k, (_, m, _, where, _) in s.q.design("place").items():
        rows[k] = {
            "issue": "",
            "marks": {"first": 2 if m == "slow" and where == "task" else 0},
        }
    results = s.location(
        rows, [j for j, k in s.q.prev.labels().items() if k.startswith("FL09")]
    )
    for row in results.values():
        assert not row["data"]["both"]
        assert len(row["task"]["both"]) == 8


def test_matched_needs_all_four_decisions_per_pass():
    jobs = s.q.design("place")
    pay = [j for j, k in s.q.prev.labels().items() if k.startswith("FL09")]
    rows = {
        k: {"issue": "", "marks": {"first": 2 if m == "slow" or where == "data" else 0}}
        for k, (_, m, _, where, _) in jobs.items()
    }
    k = next(
        k
        for k, (j, m, a, p, r) in jobs.items()
        if (j, m, a, p, r) == (pay[0], "both", "scope", "data", 1)
    )
    rows[k] = {"issue": "events", "marks": None}
    out = s.matched_locations(rows, pay, "scope")
    assert [v["n"] for v in out] == [7, 8, 7]
    assert out[2]["task"] == 7 and out[2]["data"] == 0
    assert sorted(pay[1:]) == out[2]["gain"]


def test_replay_placement_and_masked_impact():
    obj = s.check()
    scored = obj["score"]
    assert scored["issues"] == {"place": {"": 126, "events": 2}, "extract": {"": 64}}
    assert [
        len(scored["direct"][a][p]["both"]) for a in s.q.prev.ARMS for p in s.q.WHERE
    ] == [5, 8, 0, 7]
    assert len(scored["mapped"]["cpu"]["held"]) == 19
    assert len(scored["mapped"]["payment"]["switched"]) == 8
    assert all(
        v["slow"] == {"keep": 19, "review": 5}
        for v in scored["mapped"]["cpu"]["trials"]
    )
