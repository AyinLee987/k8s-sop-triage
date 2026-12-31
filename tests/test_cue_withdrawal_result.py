"""Cross-check the release using the same data that the interactive page shows."""

import json

from scripts import cue_withdrawal_result as report


def test_public_page_has_all_slots_and_no_free_text():
    html = report.render()
    assert html == report.t.DOC.with_suffix(".html").read_text(encoding="utf8")
    blob = html.split('<script id="data" type="application/json">', 1)[1].split(
        "</script>", 1
    )[0]
    data = json.loads(blob)
    assert "evidence" not in blob and '"sha":' not in blob
    assert len(data["pages"]) == len(data["labels"]) == 12
    assert sum(len(g) for g in data["old"].values()) == 24
    assert sum(len(g) for g in data["replay"].values()) == 160
    assert all(page["visible"] for page in data["pages"].values())


def test_pair_each_blind_action_with_its_own_replay():
    sealed = report.verified()
    data, cost = report.payload()
    assert sealed["usage"] == cost
    assert cost["audit"]["valid"] == 24 and cost["replay"]["total"] == 160
    chosen, miss = set(), set()
    for k, page in data["pages"].items():
        target = data["labels"][k]
        x = page["first"]["service"] != target
        y = page["last"]["service"] != target
        step = {
            (True, True): "both",
            (True, False): "first",
            (False, True): "review",
            (False, False): "neither",
        }[x, y]
        for slot, decision in data["actions"][k].items():
            assert decision in {"keep", "hide_both"}
            raw = (
                data["old"][k][slot]
                if decision == "keep"
                else data["replay"][k]["A" + slot[-1]]
            )
            if raw is None:
                miss.add(k + slot)
            elif (raw["pick"], raw["wrong"], raw["approve"]) == (
                target,
                step,
                "no" if y else "yes",
            ):
                chosen.add(k + slot)
    s = sealed["score"]["all"]
    assert len(s["keep"]["perfect"]) == 20
    assert set(s["selected"]["perfect"]) == chosen
    assert set(s["selected"]["missing"]) == miss
    assert set(s["selected"]["both"]) == {
        k for k in data["pages"] if {k + "C1", k + "C2"} <= chosen
    }


def test_later_repeats_do_not_change_policy_score():
    data, _ = report.payload()
    for group in data["replay"].values():
        for name in list(group):
            if name[-1] not in "12":
                del group[name]
    assert report.policy.score(**data) == report.verified()["score"]


def test_exploratory_disagreement_rule_matches_all_blind_choices():
    """Post hoc control. This sample has no originally incorrect willing sends."""
    data, _ = report.payload()
    triggers = set()
    for k, page in data["pages"].items():
        last = page["last"]
        for slot, mark in data["old"][k].items():
            override = last["dispatch"] == "send" and last["service"] != mark["pick"]
            if override:
                triggers.add(k + slot)
            assert data["actions"][k][slot] == ("hide_both" if override else "keep")
    assert triggers == {"q026C1", "q058C1", "q058C2", "q082C2"}
    assert all(
        page["last"]["service"] == data["labels"][k]
        for k, page in data["pages"].items()
        if page["last"]["dispatch"] == "send"
    )
