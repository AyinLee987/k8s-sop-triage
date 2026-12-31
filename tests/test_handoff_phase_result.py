"""Tests for R417 handoff comparisons."""

from scripts import handoff_phase_result as result

IDS = ["e01", "e11", "e16", "e28"]


def test_rebuild_from_frozen_minutes():
    d = result.verified()
    assert len(d["common"]) == 37 and set(IDS) & set(d["common"]) == {
        "e11",
        "e16",
        "e28",
    }
    assert d["scores"]["5"]["passed"] and not d["scores"]["10"]["passed"]
    for n, expected in [("5", 14), ("10", 5)]:
        s = d["scores"][n]
        assert len(s["rows"]) == 15 and len(s["gains"]) == expected
        assert all(r["groups"]["unlabelled"]["n"] > 0 for r in s["rows"])
        assert not s["by_event"]["e01"]["history"]


def phase(gain=(), loss=()):
    return {
        "close": {
            "ids": IDS,
            "now": list(loss),
            "history": list(gain),
            "gain": list(gain),
            "loss": list(loss),
            "added_wrong_db": [],
        },
        "groups": {},
        "events": {k: {"handoff": 45, "handoff_gap": False} for k in IDS},
        "gate": {
            "no_loss": not loss,
            "no_wrong_db": True,
            "no_other": True,
            "budget": True,
        },
    }


def test_no_other_example_no_promotion():
    batch = [phase(["e11", "e16"]) for _ in range(15)]
    verdict = result.assess(batch, set(IDS))
    assert verdict["counts"]["ex_both"] == 0
    assert verdict["gate"]["eight"] and not verdict["passed"]
    batch[5] = phase(["e28"])
    assert result.assess(batch, set(IDS))["passed"]


def test_common_sample_excludes_a_gap_in_either_arm_and_missing_handoff():
    data = {n: [phase(["e11", "e28"]) for _ in range(15)] for n in ("5", "10")}
    data["5"][1]["events"]["e28"]["handoff_gap"] = True
    data["10"][14]["events"]["e01"]["handoff"] = None
    out = result.report(data)
    assert out["common"] == ["e11", "e16"]
    for v in out["scores"].values():
        assert v["counts"]["ex_both"] == 15
        assert not v["passed"] and not v["outside"]


def test_simultaneous_majority_and_safety_at_every_offset():
    batch = [phase(["e28"]) for _ in range(7)] + [phase(["e11"]) for _ in range(8)]
    assert not result.assess(batch, {"e28"})["passed"]
    batch[7] = phase(["e28"])
    assert result.assess(batch, {"e28"})["passed"]
    for name in ("no_wrong_db", "no_other", "budget"):
        batch[-1]["gate"][name] = False
        assert not result.assess(batch, {"e28"})["passed"]
        batch[-1]["gate"][name] = True
    batch[-1] = phase(["e28", "e11"], ["e16"])
    scored = result.assess(batch, {"e28"})
    assert not scored["passed"] and scored["gains"] == list(range(8))


def test_cross_arm_count_uses_same_offset_only():
    data = {n: [phase() for _ in range(15)] for n in ("5", "10")}
    data["5"][0] = phase([], ["e11"])
    data["10"][1] = phase(["e11"])
    out = result.report(data)["current5_to_history10"]
    assert [v["net"] for v in out] == [-1, 1] + [0] * 13
