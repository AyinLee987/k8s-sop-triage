"""Synthetic calls only, including missing answers and coincidental step hits."""

from copy import deepcopy

import pytest

from scripts.outer_review_score import score


def mark(s, dispatch="hold"):
    return {"service": s, "dispatch": dispatch, "sha": "not-exported"}


def fixture():
    first, second, labels, top, one = {}, {}, {}, {}, {}
    for i in range(13):
        k = f"i{i}"
        prefix = "x" if i % 2 else "y"
        t = prefix + "-service"
        wrong = prefix + "-mongo"
        old = wrong if i < 2 else t
        first[k] = mark(old)
        second[k] = mark(old, "send")
        labels[k] = {"service": t}
        top[k] = old
        one[k] = {"A": mark(old), "B": mark(old), "C": mark(t)}
    return first, second, labels, top, [f"i{i}" for i in range(8)], one


def test_full_gate_requires_two_repetitions_and_strict_baseline_wins():
    args = fixture()
    single = score(*args)
    assert single["advance"] and single["retained"] is None
    out = score(*args, deepcopy(args[-1]))
    assert out["retained"] and out["promote"]
    assert out["stable_gain"] == ["i0", "i1"] and len(out["stable_services"]) == 2
    assert out["eligible"]["one"]["C"]["first"] == ["i0", "i1"]
    assert len(out["rest"]["one"]["C"]["service"]) == 5
    assert out["all"]["baseline"]["last"]["wrong_send"] is None
    args[3]["i0"] = "y-service"
    args[3]["i1"] = "x-service"
    tie = score(*args, deepcopy(args[-1]))
    assert tie["retained"] and not tie["promote"] and not tie["beats"]["top"]


def test_application_control_requires_exact_two_service_relation():
    args = fixture()
    first, second = args[:2]
    first["i0"] = mark("y-service")
    first["i1"] = mark("x-service")
    second["i1"] = mark("x-mongo-other")
    first["i2"] = mark("y-mongo")
    out = score(*args)
    rule = out["all"]["baseline"]["application"]
    assert "i0" in rule["service"] and "i1" not in rule["service"]
    assert "i2" in rule["service"]
    assert "i0" not in out["all"]["baseline"]["last"]["first"]


def test_coincidental_step_match_and_no_strict_exact_gain():
    args = fixture()
    for k in ("i0", "i1"):
        args[-1][k]["B"] = mark("unrelated")
    out = score(*args, deepcopy(args[-1]))
    b = out["eligible"]["one"]["B"]
    assert b["exact_wrong"] == ["i0", "i1"] and len(b["exact"]) == 8
    assert len(b["service"]) == 6
    assert out["advance"] and not out["repeat_gate"]["exact"]
    assert not out["retained"]


def test_new_error_on_remaining_five_is_checked_and_not_charged_to_rules():
    args = fixture()
    args[-1]["i8"]["C"] = mark("other")
    initial = score(*args, deepcopy(args[-1]))
    assert initial["advance"] and not initial["retained"]
    assert initial["all"]["one"]["C_vs_B"]["new_false_error"] == ["i8"]
    args[-1]["i8"]["C"] = mark("other", "send")
    assert not score(*args)["advance"]


def test_missing_call_in_any_arm_blocks_gate_and_cannot_create_a_gain():
    args = fixture()
    two = deepcopy(args[-1])
    two["i11"]["A"] = None
    out = score(*args, two)
    assert out["advance"] and not out["retained"]
    args[-1]["i0"]["B"] = None
    args[-1]["i1"]["C"] = mark("x-service", "bad")
    first = score(*args)
    assert not first["advance"]
    assert first["all"]["one"]["C_vs_B"]["service"]["gain"] == []
    assert first["all"]["one"]["C_vs_B"]["unpaired"] == ["i0", "i1"]


def test_repetition_must_correct_same_two_cases():
    args = fixture()
    two = deepcopy(args[-1])
    two["i1"]["B"] = mark("x-service")
    two["i3"]["B"] = mark("y-mongo")
    out = score(*args, two)
    assert out["stable_gain"] == ["i0"]
    assert not out["retained"]


def test_mismatched_ids_rejected():
    args = fixture()
    del args[-1]["i9"]
    with pytest.raises(ValueError):
        score(*args)


def test_t051_scores_for_service_but_never_enters_step_denominator():
    args = fixture()
    for mapping in [*args[:4], args[-1]]:
        mapping["t051"] = mapping.pop("i0")
    args[4][0] = "t051"
    args[1]["t051"] = None
    args[-1]["t051"]["A"] = mark("other", "send")
    d = score(*args)
    assert len(d["all"]["step_ids"]) == 12 and len(d["eligible"]["step_ids"]) == 7
    assert d["all"]["baseline"]["last"]["missing"] == ["t051"]
    assert d["all"]["one"]["A"]["wrong_send"] == ["t051"]
    assert d["all"]["one"]["C_vs_B"]["service"]["net"] == 2
    assert d["all"]["one"]["C_vs_B"]["service_complete"]["net"] == 1
    assert "t051" not in d["all"]["one"]["C"]["exact"]
    assert d["advance"]
    args[1]["i1"] = None
    with pytest.raises(ValueError):
        score(*args)
