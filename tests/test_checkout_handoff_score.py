import pytest

from scripts import checkout_handoff_score as a


def test_guess_is_not_grounded():
    val = a.mark("++-", "+?-", "++-")
    assert val["guess_all"] == 1 and val["complete"] == 0 and val["faithful"] == 0
    assert val["unsupported"] == 1 and val["supported_points"] == 2
    assert not val.get("false")
    assert a.first_invalid(val, val) == "draft"
    with pytest.raises(ValueError):
        a.mark("++-", "+--", "++-")


def test_missing_and_unreported_are_different():
    assert a.mark(None, "-?-", "-+-") == {"missing": 1}
    m = a.mark("???", "-?-", "-+-")
    assert m["slow_left_open"] == 1 and m["unreported_points"] == 2
    assert a.first_invalid(m, m) == "none"
    z = a.mark("+-+", "-?-", "-+-")
    assert z["extra_slow"] == 2 and z["missed_slow"] == 1
    assert a.first_invalid(m, z) == "answer"


def test_choice_improvement_requires_an_executed_correct_alternative():
    visible = {"C": "+--", "M": "?--", "logs": "??-", "both": "+--"}
    answers = {"C": "?--", "M": "+--", "logs": "??-"}
    assert a.partition(visible, "M", answers) == ("choice", [])
    assert a.partition(visible, "C", answers) == ("reading", [])
    answers["C"] = None
    assert a.partition(visible, "C", answers) == ("answer_missing", [])
    assert a.partition(visible, "M", {**answers, "C": "+--", "M": None}) == (
        "answer_missing",
        [],
    )
    answers["C"] = "+--"
    assert a.partition(visible, "M", answers) == ("choice", ["C"])
    assert a.partition(visible, "C", answers) == ("success", [])
    assert a.partition(visible, None, answers) == ("draft_missing", [])
    visible["C"] = "+?-"
    assert a.partition(visible, "C", answers) == ("limited", [])


def test_change_on_a_newly_available_point_is_not_a_corrected_mistake():
    assert a.transitions("?+-", "++-", "++-") == {
        "open_to_right": 1,
        "right_to_right": 2,
    }
    assert a.transitions("-+-", "++-", "++-") == {
        "wrong_to_right": 1,
        "right_to_right": 2,
    }
    assert a.transitions("+--", "++-", "+--") == {
        "right_to_wrong": 1,
        "right_to_right": 2,
    }


def test_matching_logs_can_require_different_methods():
    # B=4, D=0, R=1. Both assignments give P=190 and T=1.
    def view(c, m):
        ns = a.b.MS
        return a.b.states(
            a.b.bounds(
                190 * ns, ns, c * ns if c else None, m * ns if m else None, 20 * ns
            )
        )

    assert view(184, None) == "+--" and view(None, 2) == "?--"
    assert view(1, None) == "-?-" and view(None, 185) == "-+-"


def test_solve_only_from_a_single_permitted_read():
    items = a.contexts()
    assert (
        sum(any("?" not in v[k] for k in a.trial.CHOICES) for _, _, v in items.values())
        == 48
    )
    assert sum("?" not in v["both"] for _, _, v in items.values()) == 71
    assert sum("?" not in v["logs"] for _, _, v in items.values()) == 11


def test_prior_matches_all_three_suffixes_and_missing_is_preserved():
    d = a.check()
    out = d["summary"]
    assert len(out["table"]) == 72
    assert len(d["waves"]) == 3
    assert all(part["ok"] for part in d["waves"].values())
    assert out["usage"]["attempts"] == 72 + 70 * 3
    assert out["total"]["draft_missing"] == 2
    assert out["total"]["possible"] == 48
    assert (
        sum(bool(x["saves"]) for x in out["table"].values())
        == out["total"]["recovered_choice"]
    )
    assert out["table"]["27"]["status"] == "reading"
    assert out["table"]["27"]["first_invalid"] == "answer"
    d["waves"]["1"]["last"]["seal"]["sign"] = "tampered"
    with pytest.raises(ValueError):
        a.derive(d)
