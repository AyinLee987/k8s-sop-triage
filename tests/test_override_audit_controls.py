"""Synthetic pairs only."""

import json
from copy import deepcopy
from itertools import combinations, product

import pytest

from scripts.override_audit_controls import controls


def _inputs():
    pages = {
        k: {
            "case": "one",
            "group": k,
            "first": {"service": "other", "dispatch": "hold"},
            "last": {"service": "other", "dispatch": "send"},
            "real": "emailservice",
            "swap": "fake",
        }
        for k in "xy"
    }
    answers = {
        k: {
            "B": {"pick": "emailservice", "wrong": "both", "approve": "no"},
            "C": {"pick": "fake", "wrong": "both", "approve": "no"},
        }
        for k in pages
    }
    actions = {
        k: {"B1": "keep", "B2": "keep", "C1": "hide_start", "C2": "repeat"}
        for k in pages
    }
    features = {
        k: {"B": {"first": None}, "C": {"first": "emailservice"}} for k in pages
    }
    return pages, {"one": "emailservice"}, answers, actions, features


def test_rules_split_only_original_wrong_sends_and_require_all_rows_per_case():
    args = _inputs()
    args[3]["y"]["C2"] = "keep"
    before = deepcopy(args)
    result = controls(*args)
    assert args == before
    json.dumps(result)
    assert result["wrong"] == ["x", "y"]
    r = result["rules"]
    assert r["audit"]["split"] == ["x"]
    assert r["audit"]["cases"] == []
    assert r["audit"]["C"]["miss"] == r["audit"]["C"]["wrong_keep"] == 1
    assert r["audit"]["C"]["wrong_request"] == 3
    assert r["start"] == r["keep"]
    assert r["override"] == r["block"]
    assert r["override"]["B"]["disturb"] == r["keep"]["C"]["miss"] == 4
    assert r["first"] == r["email"]
    assert r["email"]["cases"] == ["one"]


def test_random_without_replacement_matches_all_two_pass_allocations():
    args = _inputs()
    out = controls(*args)["random"]
    assert out["requests"] == [2, 2] and out["n"] == 4
    options = list(combinations(("xB", "xC", "yB", "yC"), 2))
    hits = [
        sum(all(k + "C" in a and k + "B" not in a for a in pair) for k in "xy")
        for pair in product(options, repeat=2)
    ]
    assert out["split"] == sum(hits) / len(hits)
    assert out["cases"] == hits.count(2) / len(hits)
    assert out["B"]["disturb"] == out["C"]["miss"] == 2
    args[3]["y"]["C2"] = "keep"
    out = controls(*args)["random"]
    assert out["requests"] == [2, 1]
    assert out["split"] == pytest.approx(2 * (2 / 6) * (1 / 4))
    assert out["cases"] == 0
    assert out["B"]["wrong_request"] == 1.5


def test_unknown_is_a_change_but_an_unmapped_first_row_does_not_block():
    args = _inputs()
    args[0]["y"]["last"]["dispatch"] = "hold"
    args[2]["x"]["B"]["pick"] = "unknown"
    args[2]["y"]["B"]["approve"] = "yes"
    args[2]["y"]["C"] = {"pick": "emailservice", "wrong": "first", "approve": "no"}
    out = controls(*args)
    assert out["wrong"] == ["x"]
    r = out["rules"]
    assert r["override"]["B"]["request"] == 2
    assert r["override"]["B"]["wrong_request"] == 2
    assert r["first"]["B"]["keep"] == 4
    assert r["keep"]["B"]["miss"] == r["keep"]["C"]["miss"] == 4
    assert r["audit"]["cases"] == ["one"]


@pytest.mark.parametrize("missing", ["action", "reply"])
def test_missing_never_counts_as_rejection_or_separation(missing):
    args = _inputs()
    if missing == "action":
        args[3]["x"]["C1"] = None
    else:
        args[2]["x"]["C"] = None
    out = controls(*args)
    actual = out["rules"]["audit"]
    assert out["random"] is None
    assert actual["split"] == ["y"] and not actual["cases"]
    assert actual["C"]["missing"] == (1 if missing == "action" else 2)
    assert actual["C"]["request"] == 4 - actual["C"]["missing"]
    assert actual["C"]["miss"] == 0


def test_no_rejections_and_unknown_action():
    args = _inputs()
    for pair in args[3].values():
        pair.update(dict.fromkeys(pair, "keep"))
    out = controls(*args)
    assert out["random"]["split"] == out["random"]["cases"] == 0
    assert out["rules"]["audit"] == out["rules"]["keep"]
    args[3]["x"]["C2"] = "typo"
    with pytest.raises(ValueError):
        controls(*args)
