"""Review uses the visible views. Scenario labels and planted delays belong only to the scorer."""

import json

import pytest

from experiments.business import checkout_critique as critic

form = critic.form


def test_real_draft_with_too_high_lower_bound_and_unreachable_upper_bound(monkeypatch):
    ref, now = form.pair(1)
    rows = critic.parse_object(form.SAMPLE.read_bytes())["runs"]
    (row,) = [row for row in rows if row["id"] == 19279]
    first, final = row["answers"]
    text = json.dumps(first)

    def disallow(*args):
        raise AssertionError("no oracle access")

    for module, key in ((form, "pair"), (form, "answer"), (form.lab, "plan"), (form.lab, "expected")):
        monkeypatch.setattr(module, key, disallow)
    out = critic.review(ref, now, first)
    assert json.dumps(first) == text
    assert out["first"] == "B" and out["which"] == "X"
    assert list(out["issues"]) == ["B"]
    problem = out["issues"]["B"]["X"]
    assert problem["lower"]["reason"] == "outside_claim"
    assert problem["upper"] == {"reason": "unattainable", "budgets": [[[]], [[[40, "PX"], [120, "X"]]]]}
    paths = [critic.restore(v, r) for v, r in zip((ref, now), problem["lower"]["possible"], strict=True)]
    assert critic.witness.growth(ref, now, paths)[critic.lab.OUTSIDE] < first["B"][-1][0]
    assert critic.review(ref, now, {k: final[k] for k in "ABC"}) == {"first": "-", "which": "-", "issues": {}}


def test_many_mistakes_are_distinct_from_the_first_field():
    draft = form.answer(1)
    draft["A"][1:3] = [0, 50]
    draft["B"][-1] = [125, 165]
    draft["B"][0] = [-1, 1]
    draft["C"] = "P"
    out = critic.review(*form.pair(1), draft)
    assert (out["first"], out["which"]) == ("A", "PF")
    assert list(out["issues"]) == ["A", "B", "C"]
    assert out["issues"]["A"]["P"]["visible"] == [[2], []]
    assert set(out["issues"]["B"]) == {"K", "X"}
    assert out["issues"]["C"]["-"]["reason"] == "contradicted"


@pytest.mark.parametrize("i", range(6))
def test_every_single_endpoint_mutation_selects_the_correct_kind_of_evidence(i):
    ref, now = form.pair(i)
    for j, key in enumerate(form.NAMES):
        for offset, side in enumerate(("lower", "upper")):
            for change in (-1, 1):
                draft = form.answer(i)
                draft["B"][j][offset] += change
                result = critic.review(ref, now, draft)
                tag = form.CODES[j]
                assert (result["first"], result["which"]) == ("B", tag)
                issue = result["issues"]["B"][tag][side]
                if (change > 0) == (side == "lower"):
                    paths = [critic.restore(v, r) for v, r in zip((ref, now), issue["possible"], strict=True)]
                    actual = critic.witness.growth(ref, now, paths)[key]
                    assert actual == draft["B"][j][offset] - change
                else:
                    assert issue["reason"] == "unattainable"
                    assert "possible" not in issue and len(issue["budgets"]) == 2


def test_recheck_uniqueness_requires_more_than_one_possible_schedule():
    assert critic.leader_issue(*form.pair(0), "?") is None
    assert critic.leader_issue(*form.pair(1), "X") is None
    assert critic.leader_issue(*form.pair(1), "?")["reason"] == "recheck_all_layouts"
    ref, now = form.pair(0)
    result = critic.leader_issue(ref, now, "X")
    leads = set()
    for proposal in result["possible"]:
        paths = [critic.restore(v, r) for v, r in zip((ref, now), proposal, strict=True)]
        leads.add(critic.lab._leaders(critic.witness.growth(ref, now, paths)))
    assert len(leads) == 2


@pytest.mark.parametrize(
    "invalid",
    [
        [],
        [[True, "K", 0, 4]],
        [[2, "Q", 4, 44]],
        [[2, "P", 0, 44]],
        [[2, "P", 4, 45]],
        [[2, "P", 4, False]],
        [[2, "P", 4, 44], [2, "P", 4, 44]],
    ],
)
def test_reject_broken_supplements(invalid):
    with pytest.raises(ValueError):
        critic.restore(form.pair(1)[1], invalid)


def test_frozen_archive_and_controls():
    assert critic.audit() == {
        "model_archive": {"draft_checked": 12, "draft_flagged": 1, "final_checked": 12, "final_flagged": 0},
        "distinct_rule_claims": {"different_leaders": 14, "keep": 96, "recheck_all_layouts": 76},
    }
