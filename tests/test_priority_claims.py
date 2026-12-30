"""Use real numbered alternatives in the same synthetic incident and exact subset counts."""

from fractions import Fraction
from itertools import combinations

import pytest

from scripts import priority_claims as c

TABLE = {
    "L001": [2, "frontend", "bad_time"],
    "L002": [2, "frontend", "empty"],
    "L003": [2, "cartservice", "data"],
    "L004": [3, "frontend", "data"],
    "L005": [4, "frontend", "data"],
    "L006": [5, None, "unknown"],
}


def test_narrow_rule_ignores_uncertain_compound_and_negated_observations():
    assert c.narrow("frontend 查空；frontend 查空，cartservice 时间格式错误。") == [
        ["cartservice", "bad_time"],
        ["frontend", "empty"],
    ]
    assert (
        c.narrow("frontend 并非查空。若 frontend 有行？cartservice、frontend 查空。")
        == []
    )
    assert c.narrow("frontend 有行或查空。购物车 有行。") == []
    assert c.narrow("cartservice 返回未核实；frontend 未找到 Pod。") == [
        ["cartservice", "unknown"],
        ["frontend", "missing_pod"],
    ]


def test_real_codes_can_be_wrong_on_service_or_return_without_being_missing():
    claims = [["frontend", "data"]]
    for refs in (["L002"], ["L003"], ["L002", "L003"]):
        v = c.record(TABLE, refs, claims)
        assert not v["covered"] and v["uncited"] == claims and not v["absent"]
    assert c.record(TABLE, ["L004"], claims)["covered"]
    assert c.record(TABLE, ["L002", "L003"], [["cartservice", "empty"]])["absent"]


def test_citing_early_failure_only_recognizes_later_rounds_on_same_service():
    r = c.record(TABLE, ["L001"], [])
    assert r["later_data"] == ["L001"] and "covered" not in r
    d = {**TABLE, "L004": [2, "frontend", "data"], "L005": [4, "cartservice", "data"]}
    assert not c.record(d, ["L001"], [])["later_data"]


def test_unusable_citations_do_not_drop_direct_claims():
    values = [c.record(TABLE, refs, [["frontend", "data"]]) for refs in ([], None)]
    values.append(c.record(TABLE, [], []))
    stats = c.effect(values)
    assert stats["eligible"] == stats["no_valid_ref"] == stats["impossible"] == 2
    assert stats["covered"] == stats["variable"] == 0
    for refs in (["L900"], ["L001", "L001"]):
        with pytest.raises(ValueError):
            c.record(TABLE, refs, [["frontend", "empty"]])


def test_two_baselines_count_each_possible_subset_once_even_with_duplicate_states():
    covered = [["frontend", "data"], ["frontend", "empty"], ["cartservice", "data"]]
    v = c.record(TABLE, ["L003", "L004", "L002"], covered)
    assert v["covered"] and Fraction(v["same"]) == Fraction(2, 6)
    assert Fraction(v["uniform"]) == Fraction(2, 20)
    only = c.record(TABLE, ["L003"], [["cartservice", "data"]])
    assert only["same"] == "1" and c.effect([only])["certain"] == 1
    impossible = c.record(TABLE, ["L003"], [["frontend", "data"]])
    assert impossible["same"] == "0"
    assert c.effect([v, only, impossible])["delta"] == "2/3"


def test_subset_convolution_matches_exhaustive_draws():
    population = [(s, v) for _, s, v in TABLE.values()]
    possible = sorted(set(population), key=repr) + [("frontend", "missing_pod")]
    for take in range(len(population) + 1):
        draws = list(combinations(population, take))
        for n in range(1, 5):
            for target in combinations(possible, n):
                actual = sum(set(target) <= set(draw) for draw in draws)
                assert c.chance(population, set(target), take) == Fraction(
                    actual, len(draws)
                )


def test_archived_claims_recover_entire_service_histories_no_selective_gain():
    x = c.verified()
    assert x["read"] == {"ambiguous": 4, "none": 22, "stated": 4}
    assert x["all"]["covered"] == x["all"]["certain"] == 4
    assert x["all"]["same"] == "4" and x["all"]["uniform"] == "168982/451269"
    assert x["both"] == [] and x["later_data"] == 1 and not x["eligible_for_follow_up"]
    assert x["match"] == 2 and len(x["miss"]) == 6 and x["extra"] == []
    data = c.h.get(c.DOC)["data"]
    groups = 0
    for r in data["details"].values():
        if isinstance(r["read"], list):
            for s in {s for s, v in r["read"]}:
                groups += 1
                ids = {
                    k for k, (_, t, _) in data["tables"][r["episode"]].items() if t == s
                }
                assert ids and ids <= set(r["refs"])
    assert groups == 5
