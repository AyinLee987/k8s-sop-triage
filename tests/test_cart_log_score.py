"""Synthetic R426 snapshots. No transcript or archived answers required."""

import json

import pytest

from scripts.cart_log_score import score


def case(seq=1, window=1, side="inner", late=False):
    return {
        "seq": seq,
        "window": window,
        "late": late,
        "target": "xABCD",
        "expected": side,
        "visible": [side == "outer" and not late, True],
    }


def mark(located="unknown", record="none", redis="no", priority="inner"):
    return {
        "located": located,
        "record": record,
        "redis": redis,
        "priority": priority,
        "sha": "synthetic",
    }


def test_missing_evidence_is_not_a_reverse_diagnosis():
    answers = {
        "a": {
            "all": [mark("outer", "xABCD", "yes"), mark()],
            "same": [mark(priority="outer"), mark("inner", "xABCD", priority="outer")],
        }
    }
    result = score({"a": case()}, answers)
    a, b = (result["rows"]["a"][arm] for arm in ("all", "same"))
    assert a["first"] == 1
    assert a["steps"][0]["errors"] == ["hidden_record", "unsupported", "redis"]
    assert a["recovered"] and not a["corrected"]
    assert a["steps"][1]["deferred"] and a["steps"][1]["omitted"]
    assert b["first"] == 0 and b["recovered"] is None
    assert all(s["full"] and not s["priority_hit"] for s in b["steps"])
    assert result["original"]["all"]["steps"][0]["errors"] == 1
    assert result["original"]["filter"]["any"]["removed"] == 1
    assert result["original"]["filter"]["steps"][0]["priority_loss"] == 1
    assert json.loads(json.dumps(result)) == result


def test_first_at_second_step_and_incomplete_citation():
    result = score(
        {"a": case(side="outer")},
        {
            "a": {
                "all": [mark("outer"), mark("inner", "xOTHER")],
                "same": [mark("unknown", "xABCD"), mark("outer", "xABCD")],
            }
        },
    )
    a, b = (result["rows"]["a"][arm] for arm in ("all", "same"))
    assert a["first"] == 2 and a["corrected"] is None
    assert a["steps"][0]["omitted"] and not a["steps"][0]["full"]
    assert a["steps"][1]["errors"] == ["other_record", "reverse"]
    assert b["first"] == 0 and b["steps"][0]["deferred"]
    assert result["windows"]["1"]["all"]["first"] == [0, 1]


def test_distinct_windows_and_delayed_pair_do_not_inflate_support():
    cases = {
        "a": case(1, 1, "outer"),
        "b": case(2, 1, "outer"),
        "c": case(3, 2),
        "late": case(1, 1, "outer", True),
    }
    answers = {
        k: {
            "all": [
                mark("unknown", "xOTHER", redis="yes" if k != "c" else "no"),
                mark(v["expected"], "xABCD"),
            ],
            "same": [mark(), mark(v["expected"], "xABCD")],
        }
        for k, v in cases.items()
    }
    answers["late"]["same"][0] = mark("outer")
    result = score(cases, answers)
    assert result["original"]["n"] == 3 and result["late"]["n"] == 1
    assert result["original"]["visible"] == [2, 3]
    assert result["original"]["all"]["corrected"] == 3
    assert result["repeated"] == {"all": {"other_record": [1, 2]}, "same": {}}
    assert result["delay_pairs"] == {"late": "a"}
    assert result["delay"]["same"]["steps"][0]["added"] == 1
    assert result["delay"]["all"]["any"]["both"] == 1
    assert result["late"]["filter"]["any"]["both"] == 1
    assert result["late"]["all"]["steps"][1]["full"] == 1


def test_invalid_answers_are_not_paired_or_recoveries():
    result = score(
        {"a": case()},
        {
            "a": {
                "all": [mark("inner"), None],
                "same": [mark(), mark("inner", "xABCD")],
            }
        },
    )
    path = result["rows"]["a"]["all"]
    assert path["first"] is None and path["recovered"] is None
    group = result["original"]
    assert group["all"]["missing"] == 1
    assert group["all"]["steps"][1]["valid"] == 0
    assert group["filter"]["steps"][0]["removed"] == 1
    assert group["filter"]["steps"][1]["valid"] == group["filter"]["any"]["valid"] == 0


def test_no_unmatched_delay():
    with pytest.raises(ValueError, match="unmatched"):
        score(
            {"a": case(side="outer", late=True)},
            {"a": {"all": [None, None], "same": [None, None]}},
        )
