"""Synthetic, in-memory grades. No report files or model calls are used."""

import json
from copy import deepcopy

import pytest

from scripts.fv_secondary_binding import bind, project


def root(name, text, *, primary=False):
    return {
        "role": "primary" if primary else "secondary",
        "object": "demo/Deployment/" + name,
        "cause": text,
        "mechanism": "unknown",
        "evidence": [],
    }


def located(target, quote, *, ok=True, position="对"):
    return {
        "target": target,
        "quote": quote,
        "position": position,
        "mechanism": "如实未定" if ok else "没定",
        "decidable": False,
        "expected": "network",
        "ok": ok,
    }


def extra(target, quote):
    return {"target": target, "quote": quote}


def grade(causes, extras=()):
    return {
        "causes": causes,
        "extras": list(extras),
        "success": all(c["ok"] for c in causes) and not extras,
    }


def test_same_target_two_causes_original_index_and_round_trip():
    report = {
        "root_causes": [
            root("b", "one transient rejection"),
            root("a", "processing delay", primary=True),
            root("b", "sustained queue"),
        ]
    }
    g = grade(
        [located("a", "processing delay"), located("b", "sustained queue")],
        [extra("b", "transient rejection")],
    )
    before = deepcopy((report, g))
    b = bind(report, g)
    assert (report, g) == before
    assert b["labels"] == {"1": True, "3": False}
    encoded = json.dumps(b)
    assert "transient rejection" not in encoded
    assert json.loads(encoded) == b
    assert project(b, {"1": True, "3": False}) == [1, 1]
    assert project(b, {"1": True, "3": True}) == [0, 0]
    assert project(b, {"1": None}) == [0, 0]
    assert project(b, {}) == [0, 0]


def test_true_secondary_protected_by_position_not_mechanism_field():
    rows = [
        root("x", "stall", primary=True),
        root("y", "latency under review"),
        root("z", "recovered"),
    ]
    for ok in (True, False):
        g = grade(
            [located("x", "stall"), located("y", "latency", ok=ok)],
            [extra("z", "recovered")],
        )
        b = bind({"root_causes": rows}, g)
        assert b["labels"] == {"2": False, "3": True}
        assert project(b, {"2": False, "3": True}) == [int(ok)] * 2
        assert project(b, {"2": True, "3": True}) == [0, 0]


@pytest.mark.parametrize("position", ["错", "没定"])
def test_unlocated_is_not_a_positive_label_and_extra_removal_does_not_fix_it(position):
    report = {"root_causes": [root("x", "uncertain path"), root("z", "recovered")]}
    g = grade(
        [located("x", "uncertain path", ok=False, position=position)],
        [extra("z", "recovered")],
    )
    b = bind(report, g)
    assert b["labels"] == {"1": None, "2": True}
    assert project(b, {"2": True}) == [0, 0]


@pytest.mark.parametrize(
    "quote", ["", None, "y", "未提及", "wrong quote", "wrong item"]
)
def test_no_name_only_or_cross_item_credit(quote):
    roots = [root("x", "wrong item", primary=True), root("y", "slow y")]
    b = bind(
        {"root_causes": roots},
        grade([located("x", "wrong item")], [extra("y", quote)]),
    )
    assert b["labels"] == {"2": None}
    assert project(b, {"2": False}) == [0, 0]
    assert project(b, {"2": True}) == [0, 1]


def test_repeated_text_in_primary_or_other_candidate_is_ambiguous():
    roots = [
        root("x", "real failure", primary=True),
        root("y", "deploying revision one"),
        root("y", "deploying revision two"),
    ]
    roots[0]["evidence"] = [{"detail": "deploying revision one"}]
    for quote in ("deploying revision", "revision one"):
        g = grade([located("x", "real failure")], [extra("y", quote)])
        b = bind({"root_causes": roots}, g)
        assert b["labels"] == {"2": None, "3": None}
        assert project(b, {"2": True}) == [0, 1]
    assert project(b, {"3": True}) == [0, 0]


def test_conflicting_grade_links_do_not_authorize_removal():
    report = {"root_causes": [root("x", "true load and background noise")]}
    g = grade([located("x", "true load")], [extra("x", "background noise")])
    b = bind(report, g)
    assert b["labels"] == {"1": None}
    assert project(b, {"1": True}) == [0, 1]


def test_primary_and_unrelated_extras_cannot_be_discharged():
    roots = [
        root("x", "hot process"),
        root("y", "old shadow", primary=True),
        root("z", "yesterday only"),
    ]
    for leftover in (extra("y", "old shadow"), extra("other", None)):
        g = grade([located("x", "hot process")], [leftover, extra("z", "yesterday")])
        b = bind({"root_causes": roots}, g)
        assert b["labels"] == {"1": False, "3": True}
        assert project(b, {"3": True}) == [0, 0]


def test_generated_pod_nested_evidence_and_unrelated_hyphenated_name():
    pod = root("unused", "downstream call")
    pod["object"] = "ns/Pod/worker-abcde12345-a91ef"
    pod["evidence"] = [{"measurements": ["queue at 9ms", "interval doubled"]}]
    other = root("worker-api", "new route")
    other["explains"] = "no errors"
    report = {"root_causes": [pod, other]}
    b = bind(report, grade([located("worker", "interval doubled")]))
    assert b["labels"] == {"1": False, "2": None}
    assert project(b, {"2": None}) == [1, 1]
    assert project(b, {"2": True}) == [0, 1]
    assert project(b, {"1": True}) == [0, 0]
    assert bind(report, grade([located("worker", "no errors")]))["labels"]["2"] is None
    assert (
        bind(report, grade([located("worker-api", "no errors")]))["labels"]["2"]
        is False
    )


def test_grade_consistency_and_no_trigger():
    report = {"root_causes": [root("x", "excess usage", primary=True)]}
    g = grade([located("x", "excess usage")])
    assert project(bind(report, g), {}) == [1, 1]
    with pytest.raises(ValueError):
        bind(report, dict(g, success=False))
    with pytest.raises(ValueError):
        bind(report, grade([located("x", "excess usage", position="没定")]))


@pytest.mark.parametrize("moves", [{"1": True}, {"2": 1}, {2: False}, {"3": None}])
def test_only_boolean_or_missing_decisions_at_secondary_positions(moves):
    report = {"root_causes": [root("x", "slow", primary=True), root("z", "old")]}
    b = bind(report, grade([located("x", "slow")], [extra("z", "old")]))
    with pytest.raises(ValueError):
        project(b, moves)
