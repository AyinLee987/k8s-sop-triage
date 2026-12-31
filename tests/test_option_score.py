"""R330. Synthetic cases only, including duplicated tickets and absent reviews."""

import json
from copy import deepcopy

import pytest

from scripts import option_score as s


def record(service="x", claim=None, *, votes=None, dispatch="hold", order=True):
    return {
        "service": service,
        "claim": claim,
        "mention": bool(claim),
        "votes": [claim or ""] * 2 if votes is None else votes,
        "dispatch": dispatch,
        "order": order,
    }


def row(**updates):
    return {**{k: record() for k in s.ORIGINS}, **updates}


def run(rows, fixes=None):
    truth = {k: {"service": "target", "fault": "test"} for k in rows}
    return s.score(rows, truth, fixes or {})


def reply(name, *, send=False, claim=None):
    r = record(name, claim, dispatch="send" if send else "hold")
    del r["votes"]
    return r


def test_eligibility_requires_a_rule_and_two_matching_votes_on_a_hold():
    assert s.eligible(record("x", "y")) == "y"
    for r in (
        None,
        record("x", "x"),
        record("x", "y", dispatch="send"),
        record("x", None, votes=["y", "y"]),
        record("x", "y", votes=["z", "z"]),
        record("x", "y", votes=[None, "y"]),
        record("x", "y", votes=["y", ""]),
    ):
        assert s.eligible(r) is None


def test_as_assigned_counts_and_first_vs_later_are_distinct():
    claim = record("x", "target")
    rows = {
        "q001": row(
            first=claim,
            plain=claim,
            extra=record("x", "y"),
            S=record("target", order=False),
        ),
        "q002": row(S=record("x", "target", dispatch="send"), E=record("target")),
        "q003": row(S=None, E=claim),
    }
    before = deepcopy(rows)
    out = run(rows)
    assert rows == before and json.loads(json.dumps(out)) == out
    total = out["all"]
    src = total["sources"]
    assert src["S"]["n"] == 3 and src["S"]["missing"] == 1
    assert src["S"]["order"] == 1 and src["S"]["hits"] == 1
    assert src["S"]["wrong_send"] == 1 and src["S"]["confirmed"] == 1
    assert src["S"]["eligible"] == 0 and src["S"]["all"]["rule"]["gain"] == 0
    assert src["plain"]["from_first"]["claim"]["repeated"] == 1
    assert src["extra"]["from_first"]["claim"]["different_name"] == 1
    assert src["E"]["from_first"]["claim"]["new"] == 1
    assert total["paired"]["hits"] == {"S_only": 1, "E_only": 1, "missing": 1}
    assert out["pairs"]["q002"]["wrong_send"] == "S_only"
    assert out["known"]["n"] == 1 and out["other"]["n"] == 2


def test_rule_miss_reader_split_and_missing_remain_separate():
    rows = {
        "a": row(S=record(votes=["target", "target"])),
        "b": row(S=record("x", "target", votes=["target", ""])),
        "c": row(S=record("x", "target", votes=["", ""])),
        "d": row(S=record("x", "target", votes=[None, None])),
        "e": row(S=record("x", "target", votes=["other", "other"])),
    }
    a = run(rows)["all"]["sources"]["S"]
    assert a["readers"] == 2 and a["reader_only"] == 1 and a["rule_only"] == 1
    assert a["split"] == a["reader_missing"] == a["different_name"] == 1
    assert a["all"]["rule"]["gain"] == 4 and a["all"]["direct"]["gain"] == 0
    assert a["all"]["original"]["net"] == 0


def test_gate_counts_unique_new_tickets_only_and_never_excuses_a_loss():
    repair = record("x", "target")
    rows = {k: row(S=repair) for k in s.KNOWN}
    rows.update(a=row(S=repair, E=repair), b=row(extra=repair))
    out = run(rows)
    assert out["other"]["new"]["all"]["direct"]["gain_cases"] == ["a"]
    assert out["other"]["new"]["all"]["direct"]["gain"] == 2
    assert not out["advance"]["direct"]
    rows["b"]["S"] = repair
    assert run(rows)["advance"]["direct"]
    rows["q001"]["E"] = record("target", "x")
    assert not run(rows)["advance"]["direct"]


def test_missing_feedback_keeps_the_held_original_and_raw_dispatch_is_separate():
    rows = {"a": row(S=record("target", "wrong")), "b": row(E=record("x", "target"))}
    fixes = {
        ("a", "S"): {
            "generic": reply("bad", send=True, claim="target"),
            "verified": None,
        },
        ("b", "E"): {"generic": None, "verified": reply("target", send=True)},
    }
    panel = run(rows, fixes)["other"]["new"]["selected"]
    assert panel["original"]["hits"] == 1 and panel["direct"]["loss"] == 1
    assert panel["generic"]["raw"]["wrong_send"] == panel["generic"]["raw"]["rule"] == 1
    assert panel["verified"]["missing"] == panel["verified"]["gain"] == 1
    assert panel["verified"]["hits"] == 2 and panel["verified"]["loss"] == 0
    assert (
        panel["verified"]["raw"]["send"] == 1
        and not panel["verified"]["raw"]["wrong_send"]
    )


def test_verified_requires_strict_paired_improvement_and_safe_raw_results():
    rows = {k: row(S=record("x", "other")) for k in ("a", "b", "c")}
    fixes = {
        (k, "S"): {"generic": reply("x"), "verified": reply("target")}
        for k in ("a", "b")
    }
    assert run(rows, fixes)["advance"]["verified"]
    for pair in fixes.values():
        pair["generic"] = reply("target")
    assert not run(rows, fixes)["advance"]["verified"]
    for pair in fixes.values():
        pair["generic"] = reply("x")
    fixes["c", "S"] = {"generic": reply("x"), "verified": reply("other", send=True)}
    assert not run(rows, fixes)["advance"]["verified"]
    fixes["c", "S"]["verified"] = reply("other")
    for k in ("a", "b"):
        rows[k]["S"] = record("x", "target")
    assert not run(rows, fixes)["advance"]["verified"]


def test_reject_ineligible_feedback_and_mismatched_keys():
    with pytest.raises(ValueError):
        run({"a": row()}, {("a", "S"): {"generic": None, "verified": None}})
    with pytest.raises(ValueError):
        run({"a": row(S=record("x", "x"))})
    with pytest.raises(ValueError):
        s.score({"a": row()}, {}, {})
    with pytest.raises(ValueError):
        run({"a": row(S=record("x", "target"))}, {("a", "S"): {"generic": None}})
