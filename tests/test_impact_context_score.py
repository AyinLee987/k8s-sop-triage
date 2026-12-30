"""R279 tests for paired strata, conflicts and missing output."""

import pytest

from scripts import impact_context_score as s


def test_each_position_is_counted_once():
    groups = s.groups()
    slots = [(k, i) for group in groups.values() for k, i in group]
    assert len(slots) == len(set(slots)) == 20
    rows = {}
    for j, (k, arm, r) in s.q.design().items():
        answers = []
        for i in sorted(i for site, i in slots if site == k):
            p = ["explains", 1, 3]
            answers.append(
                [
                    i,
                    p if arm in ("full", "both") else [],
                    p if arm in ("stats", "both") else [],
                ]
            )
        rows[j] = {"issue": "", "marks": {"evidence": answers}}
    score = s.score(rows)
    assert score["changes"]["FV08"]["full-stats"] == {"to_outside": 3}
    assert score["changes"]["FL09"]["full-writing"] == {"unsettled": 8}
    assert score["changes"]["FL09"]["full-both"] == {"unsettled": 8}
    assert score["groups"]["unrated"]["both"]["both"]["conflict"] == ["H17"]
    rows["001"]["marks"]["evidence"][0][0] = 1
    with pytest.raises(ValueError):
        s.score(rows)


def test_loss_of_a_trace_is_not_a_repair():
    assert s.change(
        {"paired": {"k": ["current"] * 2}}, {"paired": {"k": ["outside", "missing"]}}
    ) == {"missing": 1}
    rows = {j: {"issue": "events", "marks": None} for j in s.q.design()}
    score = s.score(rows)
    assert score["changes"]["FV08"]["full-both"] == {"missing": 3}
    assert score["issues"] == {"events": 128}


def test_stable_false_attribution_and_identical_excerpts():
    obj = s.check()
    scores = obj["score"]
    assert scores["issues"] == {"": 128}
    for g, n, m in [("FV08", 3, 3), ("FL09", 8, 5)]:
        variants = scores["groups"][g]
        assert len(variants["full"]["both"]["current"]) == n
        assert len(variants["stats"]["both"]["outside"]) == m
        assert len(variants["stats"]["both"]["neither"]) == n - m
        assert all("current" not in read for read in variants["stats"]["trials"])
    assert scores["groups"]["keep"]["stats"]["paired"]["FL08-r3"] == [
        "current",
        "neither",
    ]
    marks = {
        tuple(job): obj["rows"][k]["marks"]["evidence"]
        for k, job in s.q.design().items()
    }
    same = []
    for k in s.q.names():
        i = s.q.target(k)
        if i and all(
            marks[k, "full", r][i - 2][1] == marks[k, "stats", r][i - 2][2]
            for r in (1, 2)
        ):
            same.append(k)
    assert same == ["N003", "N005"]
