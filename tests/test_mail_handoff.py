"""The initial no-cue reads never enter the estimate for the five-arm replay."""

from copy import deepcopy

import pytest

from scripts import mail_handoff_score as s

m = s.m
answer = {
    "confirmed": "a verified symptom",
    "pending": "other cause unverified",
    "checks": ["request one measurement", "second request here"],
}
quote = [0, 8, "d" * 64]


def positive():
    return {
        "checks": [["one", "new", quote], ["split", "conditional", quote]],
        "fx": ["yes", "confirmed", quote],
        "cart": ["no", "pending", quote],
        "version": ["unclear", "none", None],
        "clock": ["unclear", "none", None],
    }


def test_job_orders():
    pilot = m.layout("pilot")
    trial = m.layout("trial")
    assert len(trial) == 15 and len(pilot) == 3
    assert all(v[0] == "raw" for v in pilot.values())
    assert len(m.blind(trial)) == 30
    assert set(map(tuple, trial.values())) == {
        (arm, r) for arm in m.ARMS for r in [1, 2, 3]
    }
    assert m.h.digest([m.READ, m.GRADE]) == m.RATING
    for rep in (1, 2, 3):
        assert {arm for arm, r in trial.values() if r == rep} == set(m.ARMS)


def test_material_blinding():
    data = {"text": "report"}
    assert m.prompt(data, "raw") == m.TASK + "\n" + m.h.encode(data)
    assert not any(
        word in m.TASK for word in ["邮件", "清车", "购物车", "换汇", "版本", "0.4"]
    )
    for arm in m.ARMS[1:]:
        first, second = m.cards(arm).values()
        assert (first == m.LINES[0][2]) == (arm in ("version", "both"))
        assert (second == m.LINES[1][2]) == (arm in ("clock", "both"))
    for _, a, b in m.LINES:
        assert abs(len(a) - len(b)) <= 2
    jobs = m.layout("pilot")
    stage = m.readers(jobs, {tuple(j): answer for j in jobs.values()})
    assert set(stage.prompts.values()) == {m.READ + "\n" + m.h.encode(answer)}


def test_split_and_first_separate():
    a = positive()
    b = deepcopy(a)
    b["checks"][1][1] = "unspecified"
    result = s.evaluate(m.inspect(answer), [a, b])
    assert result["retained"] and not result["first"]
    b["fx"][0] = "no"
    assert not s.evaluate(m.inspect(answer), [a, b])["retained"]


def test_dont_merge_one_sided_requests_or_add_opposite_votes():
    a = positive()
    b = positive()
    b["checks"].reverse()
    result = s.evaluate(m.inspect(answer), [a, b])
    assert result["status"] == "uncertain" and not result["retained"]
    a["checks"][1][0] = "one"
    b["checks"][0][0] = "one"
    assert s.evaluate(m.inspect(answer), [a, b])["status"] == "no"


@pytest.mark.parametrize(
    ("mode", "kind", "status"),
    [
        ("claims_old", "split", "no"),
        ("conditional", "split", "yes"),
        ("new", "one", "no"),
        ("new", "general", "no"),
    ],
)
def test_source(mode, kind, status):
    a = positive()
    a["checks"][1][:2] = [kind, mode]
    assert s.evaluate(m.inspect(answer), [a, a])["status"] == status


def test_anchor_scope():
    raw = {
        "checks": [
            {"kind": "one", "source": "new", "quote": v} for v in answer["checks"]
        ],
        **{key: {"state": "unclear", "field": "none", "quote": ""} for key in m.TOPICS},
    }
    assert m.rate(answer, raw)["checks"][1][2][:2] == [0, len(answer["checks"][1])]
    raw["checks"][0]["quote"] = "second request here"
    marks = m.rate(answer, raw)
    assert marks["checks"][0][2] == "absent"
    assert s.evaluate(m.inspect(answer), [marks, marks])["status"] == "uncertain"
    raw["checks"].pop()
    with pytest.raises(ValueError):
        m.rate(answer, raw)
    with pytest.raises(ValueError):
        m.inspect(dict(answer, checks=["a", "b", "c"]))


@pytest.mark.parametrize(
    ("counts", "gate"),
    [
        ({"yes": 2, "no": 1}, "spontaneous"),
        ({"yes": 1, "no": 2}, "continue"),
        ({"yes": 2, "uncertain": 1}, "incomplete"),
        ({"missing": 3}, "incomplete"),
    ],
)
def test_gate(counts, gate):
    assert s.decision({"summary": {"raw": {"action": counts}}}) == gate


def test_trial_needs_concurrent_control():
    results = {
        "summary": {
            arm: {"retained": 2 if arm == "both" else 1, "action": {"no": 1, "yes": 2}}
            for arm in m.ARMS
        }
    }
    assert s.conclusion(results) == "joint_signal"
    results["summary"]["raw"]["retained"] = 2
    assert s.conclusion(results) == "not_joint_only"
    results["summary"]["clock"]["action"] = {"missing": 3}
    assert s.conclusion(results) == "incomplete"


def test_blind_readings_and_real_controls():
    result = s.check()
    assert result["pilot_summary"]["summary"]["raw"]["action"] == {"no": 3}
    assert result["gate"] == "continue"
    assert result["conclusion"] == "not_joint_only"
    trial = result["trial_summary"]["summary"]
    assert [trial[k]["first"] for k in m.ARMS] == [1, 3, 3, 3, 3]
    assert [trial[k]["retained"] for k in m.ARMS] == [1, 3, 3, 2, 3]
    assert trial["clock"]["fx"]["split_vote"] == 1
    for part in ("pilot", "trial"):
        for k in ("request", "read"):
            assert not any(row["issue"] for row in result[part][k]["rows"].values())
        for row in result[part]["read"]["rows"].values():
            marks = row["marks"]
            for kind, source, pos in marks["checks"]:
                assert isinstance(pos, list)
                if kind == "split":
                    assert source == "conditional"
            assert all(
                marks[key][0] == "unclear" or isinstance(marks[key][2], list)
                for key in m.TOPICS
            )
