"""Synthetic historical edges, with no trace data or labels from the trials."""

import json

import pytest

from scripts.dependency_guard_score import score


def event(new="b", old="a", n=3, back=0, proxy=0):
    return {
        "pick": new,
        "history": {
            "full": True,
            "seen": {new: 5, old: 6},
            "pairs": {f"{new}>{old}": n, f"{old}>{new}": back},
            "proxy": {f"{new}>{old}": proxy},
        },
        "alarm": {"linked": {f"{new}>{old}": 4}, "earlier": {f"{new}>{old}": 2}},
    }


def choice(k, old="a", dispatch="send"):
    return {"case": k, "service": old, "dispatch": dispatch}


def label(target="a", delta=5):
    return {"target": target, "delta": delta, "fault": "test"}


def test_direction_dedup_and_strata():
    events = {"q1": event(), "u1": event(), "u2": event(n=0, back=3, proxy=3)}
    decisions = {
        "a": choice("q1"),
        "b": choice("q1"),
        "c": choice("q1", dispatch="hold"),
        "d": choice("u1"),
        "e": choice("u1"),
        "f": choice("u2"),
    }
    labels = {"q1": label(delta=0), "u1": label("b", -1), "u2": label()}
    out = score(events, decisions, labels)
    assert json.loads(json.dumps(out)) == out
    q, u = out["groups"]["q"], out["groups"]["u"]
    assert q["send"]["n"] == q["send"]["conflicts"] == 2
    assert q["send"]["cases"] == 1
    assert q["hold"]["n"] == 1 and u["hold"]["n"] == 0
    assert q["send"]["nonpositive"]["n"] == 2
    assert q["send"]["pairs"]["b>a"]["policies"]["history"]["blocked_cases"] == ["q1"]
    assert q["send"]["policies"]["dataset"]["blocked"] == 2
    assert q["send"]["policies"]["interface"]["harm"] == 2
    assert q["send"]["linked"] == 2 and out["rows"]["a"]["linked"] == 4
    assert u["send"]["nonpositive"]["n"] == 2
    p = u["send"]["policies"]
    assert p["history"]["lost_cases"] == ["u1"]
    assert p["history"]["lost"] == 2 and p["history"]["harm"] == 1
    assert p["proxy"] == p["reverse"]
    assert p["proxy"]["blocked"] == 1 and p["proxy"]["hit"] == 3
    assert p["dataset"] == p["interface"]
    assert p["interface"]["gain"] == 2 and p["interface"]["harm"] == 1
    assert p["keep"]["hit"] == 1


@pytest.mark.parametrize("missing", ["full", "old", "new"])
def test_incomplete_history_falls_back_to_interface(missing):
    e = event(proxy=5)
    if missing == "full":
        e["history"]["full"] = False
    elif missing == "old":
        del e["history"]["seen"]["a"]
    else:
        e["history"]["seen"]["b"] = 0
    out = score({"q1": e}, {"j": choice("q1")}, {"q1": label()})
    r = out["rows"]["j"]
    assert r["abstain"] and r["veto"] == ["keep", "dataset"]
    assert out["groups"]["q"]["send"]["policies"]["history"]["harm"] == 1


def test_bidirectionality_single_side_and_alarm_independence():
    e = event(n=9, back=1, proxy=3)
    cases = {"q1": e, "q2": event(n=2), "q3": event(n=3, proxy=4)}
    cases["q3"]["history"]["proxy"]["a>b"] = 1
    d = {k: choice(k) for k in cases}
    labels = {k: label() for k in cases}
    out = score(cases, d, labels)
    summary = out["groups"]["q"]["send"]
    assert summary["bidirectional"] == 1
    assert summary["policies"]["history"]["blocked_cases"] == ["q3"]
    assert summary["policies"]["proxy"]["blocked_cases"] == ["q1"]
    e["alarm"] = {"linked": {}, "earlier": {}}
    assert (
        score(cases, d, labels)["groups"]["q"]["send"]["policies"]
        == summary["policies"]
    )


def test_recommendation_shortcut_and_no_proposals():
    old = "productcatalogservice"
    e = event("recommendationservice", old, n=0)
    events = {"q1": e, "q2": event(), "q3": event(), "q4": event()}
    events["q2"]["pick"] = None
    events["q3"]["pick"] = "a"
    decisions = {k: choice(k, old if k == "q1" else "a") for k in events}
    labels = {k: label(old if k == "q1" else "c" if k == "q4" else "a") for k in events}
    out = score(events, decisions, labels)
    summary = out["groups"]["q"]["send"]
    assert summary["no_pick"] == 1 and summary["conflicts"] == 2
    assert summary["excluding_catalog"]["n"] == 3
    assert summary["policies"]["catalog"]["blocked_cases"] == ["q1"]
    assert summary["policies"]["history"]["veto"] == 1
    assert summary["policies"]["history"]["blocked"] == 0
    assert summary["policies"]["interface"]["hit"] == 2
    assert out["rows"]["q2"]["veto"] == out["rows"]["q3"]["veto"] == []


def test_empty():
    assert score({}, {}, {})["groups"]["u"]["send"]["policies"]["history"]["hit"] == 0
