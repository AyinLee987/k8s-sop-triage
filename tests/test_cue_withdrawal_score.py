"""Synthetic receipts only."""

import json

import pytest

from scripts.cue_withdrawal_score import score


def mark(pick="p", step="neither", approve="yes"):
    return {"pick": pick, "wrong": step, "approve": approve, "sha": "not-published"}


def inputs():
    pages = {
        k: {
            "first": {"service": "p"},
            "last": {"service": "p", "dispatch": "hold" if k == "h" else "send"},
            "cue": "y" if k != "n" else "p",
            "conflict": k != "n",
        }
        for k in ("x", "n", "h")
    }
    labels = {"x": "p", "n": "p", "h": "y", "unused": "z"}
    ok, fail, held = mark(), mark("y", "both", "no"), mark("y", "both", "no")
    old = {
        "x": {"C1": fail, "C2": ok},
        "n": {"C1": ok, "C2": ok},
        "h": {"C1": held, "C2": held},
    }
    actions = {
        "x": {"C1": "hide_votes", "C2": "hide_start"},
        "n": {"C1": "keep", "C2": "repeat"},
        "h": {"C1": "hide_both", "C2": "keep"},
    }
    replay = {k: {a + i: old[k]["C" + i] for a in "ABSC" for i in "12"} for k in pages}
    replay["x"].update(S1=ok, S2=fail, B2=ok)
    replay["n"].update(C2=mark("unknown"), A1=fail)
    replay["h"]["A1"] = mark("y", "both", "yes")
    return pages, labels, old, actions, replay


def test_paired_slots_and_permuted_action_expectations():
    result = score(*inputs())
    assert "not-published" not in json.dumps(result)
    policies = result["all"]
    selected = policies["selected"]
    assert policies["keep"]["perfect"] == ["hC1", "hC2", "nC1", "nC2", "xC2"]
    assert policies["hide_votes"]["loss"] == ["xC2"]
    assert policies["hide_start"]["loss"] == []
    assert selected["gain"] == ["xC1"]
    assert selected["loss"] == ["hC1", "nC2"]
    assert selected["stable_gain"] == selected["both"] == ["x"]
    assert selected["stable_loss"] == ["h", "n"]
    assert selected["unknown"] == ["nC2"]
    assert selected["right_to_wrong"] == []
    assert policies["hide_both"]["right_rejected"] == ["nC1", "xC1"]
    assert result["conflict"]["selected"]["n"] == 4
    assert result["held"]["selected"]["hold_approved"] == ["hC1"]
    assert result["fallback"] == {
        "n": 4,
        "missing": [],
        "right": ["nC1", "nC2", "xC1", "xC2"],
        "fallback": ["xC1"],
        "both": ["n", "x"],
        "service_rate": 1,
    }
    assert result["random"] == {"gain": 1 / 6, "loss": 4 / 6, "perfect": 4.5}


def test_missing_is_neither_loss_nor_gain_and_no_random():
    p, l, o, a, r = inputs()
    a["n"]["C2"] = None
    r["x"]["S1"] = None
    o["h"]["C1"] = None
    out = score(p, l, o, a, r)
    chosen = out["all"]["selected"]
    assert out["missing_action"] == ["nC2"]
    assert chosen["missing"] == ["nC2", "xC1"]
    assert chosen["unpaired"] == ["hC1", "nC2", "xC1"]
    assert not any(chosen[f] for f in ("gain", "loss", "stable_gain", "stable_loss"))
    assert out["random"] is None


def test_extras_are_not_policy_repeats_and_gaps_are_not_filled():
    p, l, o, a, r = inputs()
    base = score(p, l, o, a, r)
    for k in ("x", "h"):
        r[k].update({v + i: mark("unknown") for i in "3456" for v in "ABSC"})
    assert score(p, l, o, a, r) == base
    r["n"]["S1"] = None
    out = score(p, l, o, a, r)
    assert out["all"]["selected"] == base["all"]["selected"]
    assert out["all"]["hide_votes"]["missing"] == ["nC1"]
    assert out["random"] is None


@pytest.mark.parametrize("bad", ["bad_action", "missing_replay", "missing_slot"])
def test_reject_bad_links(bad):
    p, l, o, a, r = inputs()
    if bad == "bad_action":
        a["n"]["C1"] = "not_a_policy"
    elif bad == "missing_replay":
        del r["n"]["B1"]
    else:
        del o["x"]["C1"]
    with pytest.raises(ValueError):
        score(p, l, o, a, r)
