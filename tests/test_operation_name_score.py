"""Synthetic application, database and non-database alternatives for R407."""

import json

import pytest

from scripts.operation_name_score import score


def answer(name, dispatch="hold"):
    return {"service": name, "dispatch": dispatch, "sha": "private"}


def example():
    groups = {}
    old = {}
    replies = {}
    labels = {}
    for n in range(7):
        k = f"case{n}"
        groups[k] = ("find", "repository", "both")[n % 3]
        prefix = "a" if n % 2 else "b"
        labels[k] = {"service": prefix + "-service"}
        app = answer(prefix + "-service")
        db = answer(prefix + "-mongo")
        initial = db if n < 5 else app
        old[k] = {"B": initial, "D": initial}
        replies[k] = {"O": initial, "C": initial, "X": db if n == 6 else app}
    return groups, old, replies, labels


def test_stable_gains_and_reverse_opportunities():
    g, b, r, l = example()
    b["extra"] = {}
    l["extra"] = {}
    out = score(g, b, r, l)
    assert out["passed"] and "private" not in json.dumps(out)
    main = out["main"]
    assert main["n"] == 7 and main["arms"]["O"]["hit"] == 2
    assert main["opportunity"] == main["stable_fix"] == [f"case{i}" for i in range(5)]
    assert main["reverse_opportunity"] == ["case5", "case6"]
    assert main["stable_reverse"] == ["case6"]
    assert main["pairs"]["OX"]["net"] == main["pairs"]["CX"]["net"] == 4
    assert main["pairs"]["BO"]["changed"] == []
    assert out["strata"]["find"]["main"]["n"] == 3
    assert out["strata"]["repository"]["main"]["n"] == 2
    assert out["strata"]["both"]["main"]["n"] == 2


def test_same_outcome_as_control_or_added_misdispatch_fails_gate():
    g, b, r, l = example()
    for row in r.values():
        row["C"] = row["X"]
    out = score(g, b, r, l)
    assert not out["gate"]["positive"] and not out["passed"]
    g, b, r, l = example()
    r["case6"]["X"] = answer("b-mongo", "send")
    out = score(g, b, r, l)
    assert out["main"]["pairs"]["OX"]["new_wrong_send"] == ["case6"]
    assert out["gate"]["positive"] and not out["gate"]["safe"] and not out["passed"]


def test_absent_control_and_failed_calls_are_different():
    g, b, r, l = example()
    del r["case0"]["C"]
    r["case1"]["C"] = None
    r["case2"]["O"] = None
    r["case3"]["X"] = None
    b["case4"]["D"] = None
    out = score(g, b, r, l)
    assert out["unmatched_C"] == ["case0"]
    assert out["missing"] == {
        "C": ["case1"],
        "O": ["case2"],
        "X": ["case3"],
        "B": [],
        "D": ["case4"],
    }
    assert out["all"]["n"] == 5 and out["main"]["n"] == 3
    assert out["main"]["pairs"]["DO"]["n"] == 2
    assert out["main"]["opportunity"] == []
    assert out["main"]["pairs"]["OX"]["gain"] == ["case4"]
    assert not out["passed"]


def test_only_exact_suffix_replacement_counts():
    g, b, r, l = example()
    for i, db in enumerate(
        ("b-mongo-alt", "other-mongo", "b-mongo", "a-mongo", "b-service-mongo")
    ):
        k = f"case{i}"
        if i == 2:
            l[k]["service"] = "b"
        if i in (3, 4):
            l[k]["service"] = ("a" if i == 3 else "b") + "-service-service"
        b[k]["B"] = b[k]["D"] = r[k]["O"] = answer(db)
    out = score(g, b, r, l)
    assert out["main"]["opportunity"] == ["case4"]
    assert not out["gate"]["reproduced"]


def test_natural_variation_and_insufficient_diversity():
    g, b, r, l = example()
    b["case1"]["B"] = answer("a-service", "send")
    b["case2"]["D"] = answer("b-service")
    out = score(g, b, r, l)
    assert out["main"]["pairs"]["BO"]["loss"] == ["case1"]
    assert out["main"]["pairs"]["BO"]["intent_changed"] == ["case1"]
    assert out["main"]["pairs"]["DO"]["loss"] == ["case2"]
    assert not out["gate"]["reproduced"]
    g, b, r, l = example()
    for k in ("case1", "case3"):
        r[k]["X"] = r[k]["O"]
    out = score(g, b, r, l)
    assert out["gate"]["stable"] and not out["gate"]["diverse"]
    assert not out["passed"]


def test_empty_and_unmatched():
    assert not score({}, {}, {}, {})["passed"]
    g, b, r, l = example()
    del r["case0"]
    with pytest.raises(ValueError):
        score(g, b, r, l)
