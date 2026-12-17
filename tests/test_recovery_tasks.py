"""Scoring checkout decisions is independent of the source identifiers and injected treatments."""

from copy import deepcopy

import pytest
from test_business_refusal_field import pack, trials

from experiments.business import recovery_score as score
from experiments.business import recovery_tasks as tasks


def _case():
    return {
        "x": "R",
        "map": [{"base": 1, "X": 2, "W": 3, "XW": 4}, {"base": 5, "X": 6, "W": 5, "XW": 6}],
        "rows": [
            [200, [205] * 3, [1] * 3],
            [80, [180] * 3, [1] * 3],
            [180, [180] * 3, [0] * 3],
            [79, [79, 80, 81], [0] * 3],
            [200, [210] * 3, [0] * 3],
            [45, [72] * 3, [0] * 3],
        ],
    }


def _captures():
    batches = {}
    for p, profile in tasks.PROFILES.items():
        for rep in (1, 2):
            data = trials()
            data["trials"] *= 4
            data["orders"] = 284
            data = pack(data)
            data["profile"] = profile
            data["batch"] = f"{len(batches):016x}"
            for i, block in enumerate(data["trials"]):
                for key, page in block.items():
                    page["source"] = f"{data['batch']}/{profile}/{i}/{key}"
            batches[p, rep] = data
    return batches


def test_sheet_is_anonymous_paired_repeatable_and_not_linked_to_original_objects():
    source = _captures()
    frozen = deepcopy(source)
    books = tasks.build(source)
    assert source == frozen and len(books) == 3
    assert tasks.digest(books) == tasks.digest(tasks.build(source))
    assert sum(len(b) for b in books) == 18
    for b in books:
        text = tasks.sheet(b)
        assert "H110" not in text and "G011" not in text and "0000000000000000" not in text
        for case in b.values():
            a, other = (set(m.values()) for m in case["map"])
            assert a.isdisjoint(other) and a | other == set(range(1, len(case["rows"]) + 1))
    for i in range(1, 4):
        assert (tasks.EXTRA in tasks.review(i)) != (tasks.EXTRA in tasks.review(i + 3))


@pytest.mark.parametrize("mode", ["same", "bad", "repeat", "profile"])
def test_projection_rejects_missing_invalid_or_repeated_batches(mode):
    inputs = _captures()
    if mode == "same":
        inputs["u", 2] = inputs["u", 1]
    if mode == "bad":
        for item in inputs.values():
            for block in item["trials"]:
                block["G111"]["rows"][1]["own_us"] = 0
    if mode == "repeat":
        inputs.pop(("g", 1))
    if mode == "profile":
        inputs["s", 2]["profile"] = "uniform"
    with pytest.raises(ValueError):
        tasks.build(inputs)


def test_unknown_on_one_slice_does_not_hide_a_counterexample_on_the_other():
    case = _case()
    assert score.reference(case, 2) == ["XW", "-2", "-3", "4+6"]
    assert score.reference(case, 3) == ["N", "-2", "-3", "-4"]
    case["rows"][2][2][1] = 1
    assert score.reference(case, 2) == ["XW", "-2", "-5", "4+6"]
    case["rows"][5][2][2] = 1
    assert score.reference(case, 2) == ["U", "-2", "-5", "?6"]
    assert score.reference(case, 3) == ["N", "-2", "-5", "-4"]


def test_wait_condition_priority_and_background_rejection_are_independent():
    case = _case()
    case["rows"][1][0] = 81
    assert score.reference(case, 2) == ["U", "?2", "-3", "4+6"]
    case["x"] = "B"
    assert score.reference(case, 2) == ["U", "?2", "-3", "?4"]
    for i in [1, 3, 5]:
        case["rows"][i][0] = 180
    assert score.reference(case, 2) == ["XW", "-2", "-3", "4+6"]


def test_net_supported_revisions_do_not_mix_abstention_and_citation_edits():
    key = ["XW", "-2", "-3", "4+6"]
    wrong = ["W", "-2", "-3", "4+6"]
    missing = ["U", "?2", "-3", "4+6"]
    citation = ["XW", "-2", "-5", "4+6"]
    report = score._count(
        [
            (wrong, key, key),
            (key, wrong, key),
            (citation, key, key),
            (missing, key, key),
            (wrong, missing, missing),
        ]
    )
    assert report["fixed"] == report["lost"] == 1 and report["net"] == 0
    assert report["choice_fixed"] == 3 and report["citation_only"] == 1
    assert report["abstention_resolved"] == report["overclaim_retracted"] == 1
    with pytest.raises(ValueError):
        score._state(["W", False, "-2", "-3"], key)


def test_pairs_keep_original_first_error_denominator():
    groups = [{"A": _case()} for _ in range(3)]
    correct = [score.reference(_case(), n) for n in (2, 3)]
    responses = deepcopy(
        {round_: [{"A": deepcopy(correct)} for i in range(6)] for round_ in ("first", "second")}
    )
    for r in (0, 3):
        responses["first"][r]["A"][0][0] = "W"
    responses["second"][3]["A"][0][0] = "U"
    result = score.score(groups, responses)
    assert result["paired"]["shared_wrong"] == result["paired"]["only_review"] == 1
    assert result["arms"]["review"]["all"]["fixed"] == 1
    assert result["arms"]["checklist"]["all"]["fixed"] == 0
    assert result["arms"]["checklist"]["whole"]["initial_right_choice"] == 3


def test_frozen_trial_has_no_initial_error_or_claim_of_a_repair(tmp_path):
    import json

    dest = tmp_path / "summary.json"
    score.main(["--out", str(dest)])
    result = json.loads(dest.read_bytes())
    assert not result["paired"]["shared_wrong"]
    for arm in ("review", "checklist"):
        stats = result["arms"][arm]["all"]
        assert stats["questions"] == stats["initial_exact"] == stats["final_exact"] == 36
        assert stats["transitions"] == {"hold_hold": 9, "supported_supported": 27}
        assert not stats["fixed"] and not stats["lost"] and not stats["initial_wrong_concrete"]
    with pytest.raises(FileExistsError):
        score.main(["--out", str(dest)])


def test_frozen_answers_cannot_be_replaced_silently(tmp_path, monkeypatch):
    path = tmp_path / "tampered.json"
    old = score._FIXTURE.read_bytes()
    new = old.replace(b'"-6"', b'"-5"', 1)
    assert new != old
    path.write_bytes(new)
    monkeypatch.setattr(score, "_FIXTURE", path)
    with pytest.raises(ValueError):
        score.replay()
