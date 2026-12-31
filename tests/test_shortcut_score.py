"""R410. A saved review and a recovered diagnosis are different events."""

import pytest

from scripts.shortcut_score import score


def case(t="a", truth="a", new="a", b="b"):
    return {
        "a": "a",
        "b": b,
        "T": t,
        "M": None,
        "truth": truth,
        "old": "a",
        "new": new,
        "send": True,
    }


def test_third_service_is_not_automatically_a_recovery():
    s = score(
        {"x": case("d", "c", "c"), "y": case(None, "a"), "z": case("b", "c", "a")}, True
    )
    m = s["changed"]["methods"]
    assert m["T"]["fortuitous_both"] == ["x"]
    assert not m["T"]["service"]
    assert m["T"]["missing"] == ["y"]
    assert m["H_new"]["service"] == ["x", "y"]
    assert m["H_new"]["wrong_send_missed"] == ["z"]
    assert s["fallback"] == ["x", "y"]
    assert s["direct_both"] == ["z"]
    assert not s["gate"]["new"]


def test_hidden_harm_with_no_net_loss_fails_per_ticket():
    rows = {"x": case("b", "b", "a"), "y": case("a", "b", "b")}
    s = score(rows, True)
    assert s["diffs"]["new"]["H_new"]["service"] == {"gain": ["x"], "loss": ["y"]}
    assert s["diffs"]["new"]["H_new"]["right_send_rejected"]["loss"] == ["y"]
    assert not s["gate"]["new"]
    assert not s["gate"]["not_below_last"]


def test_reject_both_and_same_name_have_their_own_outcomes():
    rows = {"x": case("a", "c"), "y": case("c", "a", b="a"), "z": case("b", "b", b="a")}
    s = score(rows)
    assert s["changed"]["methods"]["reject"]["exact"] == ["x"]
    assert not s["changed"]["methods"]["reject"]["service"]
    assert s["same"]["methods"]["T"]["false_alarm"] == ["y"]
    assert s["same"]["methods"]["T"]["exact"] == ["z"]
    assert "H_new" not in s["changed"]["methods"]


def test_threshold_and_missing_independent_answers():
    rows = {str(i): case() for i in range(9)}
    assert all(score(rows, True)["gate"].values())
    rows["1"]["T"] = None
    assert not score(rows, True)["gate"]["saved"]
    rows["1"]["new"] = None
    with pytest.raises(ValueError):
        score(rows, True)
