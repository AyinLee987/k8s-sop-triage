"""Check the stage decision and savings against the grade ledger."""

from copy import deepcopy

import pytest

from scripts import skip_review_result as r


def test_never_skip_a_possible_acceptance_under_u():
    data = r.verified()
    checks = data["checks"]
    assert data["advance"] and all(checks.values())
    full, u, c = (data["groups"][k] for k in ("full", "U", "C"))
    assert full["T"] == u["T"]
    assert c["T"] == full["T"]
    assert [v["count"] for v in (full, u, c)] == [18, 12, 10]
    assert [v["tokens"][0][0] for v in (full, u, c)] == [371297, 250600, 207070]
    assert data["matched"]["histogram"] == {"17": 2, "18": 1}
    assert c["all"]["vs_original"]["whole"] == [["313-FL08", 1]]
    assert c["all"]["split"] == ["313-FL08"]


def test_different_ways_of_saving_calls():
    data = r.verified()
    ab = data["groups"]
    assert ab["A"]["T"]["stable"] == 16 and ab["B"]["T"]["stable"] == 17
    assert ab["B"]["T"]["vs_full_T"]["whole"] == [["287-FL04", 1], ["287-FL04", 2]]
    assert len(data["usage"]) == 18 and "318-H01" not in data["usage"]


def test_no_gain_can_compensate_for_new_extra_or_loss():
    good = {"success": "yes", "causes": [{"credit": "yes"}], "extra": [0, 0]}
    old = {"a": [good, deepcopy(good)]}
    new = deepcopy(old)
    new["a"][0]["extra"][1] = 1
    new["a"][1]["causes"][0]["credit"] = "split"
    new["a"][1]["success"] = "no"
    assert r.losses(old, new) == {
        "whole": [["a", 2]],
        "credit": [["a", 2, 1]],
        "extra": [["a", 1]],
    }


def test_missing_site_cannot_lower_call_count():
    rows = r.s.verified()
    costs = r.usage(rows)
    costs.pop("318-H02")
    with pytest.raises(ValueError):
        r.tabulate(rows, {}, costs)
