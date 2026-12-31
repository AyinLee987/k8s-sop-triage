import json
from fractions import Fraction

import pytest

from scripts.judge_joint import analyze


def vote(ok, *, strict=None, credit=None, extra=0):
    return {
        "success": ok,
        "strict": ok if strict is None else strict,
        "credit": [ok] if credit is None else credit,
        "extra": extra,
    }


YES, NO = vote(True), vote(False)


def site(first, second, chosen="x"):
    return {
        "ballots": {"x": first, "y": second},
        "take": {"keep": ["x", "x"], "T": ["y", "y"], "C": [chosen, chosen]},
    }


def test_pair_range_is_not_subtraction_of_marginal_extremes():
    item = site([NO, YES], [YES, YES])
    item["take"]["T"] = ["x", "y"]
    item["ballots"].update({f"unused{i}": [YES, NO] for i in range(100)})
    out = analyze({"a": item}, [("T", "keep"), ("C", "keep")])
    assert json.loads(json.dumps(out)) == out
    main = out["success"]
    assert main["groups"]["keep"]["stable"] == main["groups"]["T"]["stable"] == [0, 1]
    assert main["comparisons"]["T_keep"]["stable"] == [0, 0]
    assert main["comparisons"]["T_keep"]["total"] == [0, 1]
    assert main["comparisons"]["C_keep"]["total"] == [0, 0]
    assert main["matched"] is None
    assert not any(out["losses"]["C_keep"].values())


def test_swapping_reports_has_no_total_effect_despite_per_copy_losses():
    item = site([YES, NO], [NO, YES])
    item["take"] = {"A": ["x", "y"], "B": ["y", "x"]}
    result = analyze({"one": item}, [("B", "A")])
    delta = result["success"]["comparisons"]["B_A"]
    assert delta["by_copy"] == [[-1, 1], [-1, 1]]
    assert delta["stable"] == delta["total"] == [0, 0]
    assert result["losses"]["B_A"]["whole"] == [
        ["one", 1, {"x": 1, "y": 1}],
        ["one", 2, {"x": 2, "y": 2}],
    ]


def test_one_complete_ballot_per_event_including_secondary_credit_and_extras():
    good = vote(True, credit=[True, True])
    second = vote(False, credit=[True, False])
    extra = vote(False, credit=[True, True], extra=1)
    item = site([good, good], [second, extra])
    result = analyze({"one": item}, [("T", "keep")])
    changes = result["losses"]["T_keep"]
    assert changes["credit"] == [["one", r, 2, {"x": 1, "y": 1}] for r in (1, 2)]
    assert changes["extra"] == [["one", r, {"x": 1, "y": 2}] for r in (1, 2)]
    assert len(changes["whole"]) == 2


def test_known_and_possible_sites_and_strict_vs_v4():
    loose = vote(True, strict=False)
    sites = {
        "z": site([NO, NO], [loose, loose]),
        "a": site([NO, YES], [NO, YES]),
        "b": site([YES, YES], [NO, NO]),
    }
    out = analyze(sites, [("T", "keep")])
    result = out["success"]["comparisons"]["T_keep"]
    assert result["gain"] == {"certain": ["z"], "possible": ["a", "z"]}
    assert result["loss"] == {"certain": ["b"], "possible": ["a", "b"]}
    assert result["stable"] == [-1, 1]
    assert out["strict"]["comparisons"]["T_keep"]["stable"] == [-2, 0]
    assert out == analyze(dict(reversed(list(sites.items()))), [("T", "keep")])


def test_fractional_matched_ranges_share_the_same_original():
    sites = {"a": site([NO, YES], [YES, YES]), "b": site([YES, YES], [NO, NO], "y")}
    weights = {"a": Fraction(1, 3), "b": Fraction(1, 2)}
    out = analyze(sites, [("C", "T")], weights)
    for metric in ("success", "strict"):
        assert out[metric]["matched"] == {
            "stable": ["-5/6", "-1/2"],
            "by_copy": [["-5/6", "-1/2"]] * 2,
            "total": ["-5/3", "-1"],
        }


def test_weighted_copy_extrema_cannot_be_added_independently():
    item = site([NO, YES], [YES, NO])
    item["take"]["T"] = ["x", "y"]
    item["take"]["C"] = ["y", "x"]
    item["take"]["keep"] = ["x", "y"]
    match = analyze({"s": item}, [], {"s": Fraction(1, 4)})["strict"]["matched"]
    assert match["by_copy"] == [["-1", "1"]] * 2
    assert match["stable"] == match["total"] == ["0", "0"]


def test_bad_weights_are_not_silently_imputed():
    data = {"s": site([NO, YES], [NO, NO])}
    for bad in ({"t": Fraction(1)}, {"s": Fraction(-1)}, {"s": 0.3}):
        with pytest.raises(ValueError):
            analyze(data, [], bad)
