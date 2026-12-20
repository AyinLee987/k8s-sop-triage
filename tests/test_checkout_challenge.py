from copy import deepcopy

import pytest

from experiments.business import checkout_challenge as study


def test_interval_and_leader_examples_are_not_model_accuracy():
    assert study.audit() == {
        "archive_19279": {"default": False, "targeted": True},
        "bounds": {
            "narrow": 72,
            "wide": 72,
            "unchanged_controls": 6,
            "default_refuted": 53,
            "targeted_refuted": 72,
        },
        "old_rule": {"claims": 14, "default_refuted": 0, "targeted_refuted": 14},
    }


def test_real_error_changes_example_without_stating_the_answer():
    a, b = study.form.pair(1)
    draft = study.form.answer(1)
    draft["B"][-1] = [125, 165]
    previous = deepcopy(draft)
    original, selected = [study.format_review(a, b, draft, arm) for arm in study.ARMS]
    assert original.splitlines()[:-1] == selected.splitlines()[:-1]
    assert original.endswith("#2 P[4,4]") and selected.endswith("#2 P[4,44]")
    assert all(
        token not in selected for token in ("125", "165", "first", "which", "B.X", "正确", "错误", "答案")
    )
    assert previous == draft


def test_first_refutable_interval_precedes_an_inconsistent_leader():
    a, b = study.form.pair(1)
    draft = study.form.answer(1)
    draft["B"][1][0] = 0
    draft["B"][-1] = [125, 165]
    draft["C"] = "P"
    example = study.select(a, b, draft, "targeted")
    paths = study.restore(a, b, example)
    delta = study.lab.growth(a, b, paths)
    assert delta["GetProduct"] == -40 and delta[study.components.OUTSIDE] == 160


@pytest.mark.parametrize("i", range(6))
def test_a_sufficiently_wide_interval_cannot_be_refuted_by_one_example(i):
    a, b = study.form.pair(i)
    v = study.form.answer(i)
    v["B"] = [[s - 10, e + 10] for s, e in v["B"]]
    assert study.format_review(a, b, v, "targeted") == study.format_review(a, b, v, "default")
    assert not study._outside(a, b, study.select(a, b, v, "targeted"), v)


def test_no_different_example_when_only_visible_sum_wrong():
    a, b = study.form.pair(2)
    draft = study.form.answer(2)
    draft["A"][1] += 40
    assert study.select(a, b, draft, "targeted") == study.select(a, b, draft, "default")
    with pytest.raises(ValueError):
        study.select(a, b, draft, "invalid")
