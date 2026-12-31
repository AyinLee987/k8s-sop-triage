"""R398 synthetic cases with and without a service conflict."""

import json

import pytest

from scripts.first_hop_score import score


def row(case, old, new, pair="a>b", dispatch="send"):
    return {
        "case": case,
        "pair": pair,
        "old_hit": old,
        "interface_hit": new,
        "dispatch": dispatch,
    }


def signal(strict=False, absent=False, invisible=False):
    return {"strict": strict, "absent": absent, "invisible": invisible}


def test_overlap_thresholds_and_repeated_cases():
    events = {
        "u1": signal(True, True),
        "u2": signal(False, True, True),
        "u3": signal(True, True),
    }
    rows = {
        "u1T": row("u1", True, False),
        "u1M": row("u1", True, False),
        "u2T": row("u2", False, True),
        "u2M": row("u2", False, False),
        "u3T": row("u3", True, True, None),
        "u3M": row("u3", False, True, dispatch="hold"),
    }
    out = score(events, rows)
    assert json.loads(json.dumps(out)) == out
    s = out["u"]["send"]
    assert s["n"] == 5 and s["conflict_cases"] == ["u1", "u2"]
    p = s["policies"]
    assert p["strict"]["blocked"] == ["u1M", "u1T"]
    assert p["strict"]["blocked_cases"] == ["u1"]
    assert p["strict"]["net_vs_interface"] == 2
    assert p["strict"]["gain"] == ["u2T"]
    assert p["keep"] == p["absent"]
    assert p["keep"]["lost_cases"] == ["u2"]
    assert p["interface"]["harm"] == ["u1M", "u1T"]
    assert p["invisible"]["lost"] == ["u2T"]
    assert p["invisible"]["veto"] == ["u2M", "u2T"]
    assert out["u"]["hold"]["policies"]["strict"]["lost"] == ["u3M"]
    assert out["q"]["send"]["n"] == 0


def test_catalog_exclusion_preserves_other_pairs():
    events = {"q1": signal(True, True), "q2": signal(True, True)}
    rows = {
        "q1": row("q1", True, False, "recommendationservice>productcatalogservice"),
        "q2": row("q2", True, False, "productcatalogservice>recommendationservice"),
    }
    send = score(events, rows)["q"]["send"]
    assert send["policies"]["strict"]["blocked"] == ["q1", "q2"]
    assert send["excluding_catalog"]["policies"]["strict"]["blocked"] == ["q2"]


def test_invalid_signal_is_not_a_veto():
    with pytest.raises(ValueError):
        score({"q1": signal("false")}, {"q1": row("q1", True, False)})
