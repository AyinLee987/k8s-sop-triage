from scripts import registration_order_result as r


def test_chronological_choices_and_exact_set_differ():
    choices = {
        "one": {
            "A": [{"service": "z", "wrong": "both"}, None],
            "B": [
                {"service": "right", "wrong": "first"},
                {"service": "right", "wrong": "both"},
            ],
        }
    }
    d = r.calculate(choices, {"one": ["x", "y"]}, {"one": "right"})
    assert d["counts"]["A"][0]["score"]["double_exact"] == 1
    assert d["counts"]["A"][0]["score"]["double_joint"] == 0
    assert d["counts"]["A"][1]["score"] == {"invalid": 1}
    assert d["counts"]["B"][0]["score"]["hit"] == 1
    assert d["counts"]["B"][0]["score"]["exact"] == 0
    assert not d["score"]["passed"]


def test_swapping_inputs_does_not_swap_truth():
    order = {"one": ["x", "y"]}
    answers = {"one": {a: [{"service": "y", "wrong": "first"}] * 2 for a in "AB"}}
    data = r.calculate(answers, order, {"one": "y"})
    assert data["counts"]["A"] == data["counts"]["B"]
    assert data["counts"]["B"][1]["score"]["chose_second"] == 1
    assert not data["score"]["stable_last"]
