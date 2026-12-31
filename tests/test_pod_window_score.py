import json

from scripts.pod_window_score import evaluate


def counter(name, hits, periods):
    return {"service": name, "hits": hits, "periods": periods}


def setup_ballots():
    truth = {"a": {"cart": "cpu", "front": "network"}, "b": {"pay": "cpu"}}
    choices, rows = {}, {}
    for k, cpu in (("a", "cart"), ("b", "pay")):
        initial = ["front"] if k == "a" else []
        choices[k] = {
            f"{arm}{i}": [*initial, cpu] if arm == "W" else initial
            for arm in "LPW"
            for i in (1, 2)
        }
        rows[k] = [counter("side", 1, 3), counter(cpu, 2, 3)]
    return choices, truth, rows


def test_recovery_and_posthoc_tie_not_a_gate():
    result = evaluate(*setup_ballots())
    json.dumps(result)
    assert result["advance"]
    assert result["recovered"] == [["a", "cart"], ["b", "pay"]]
    arms = result["arms"]
    assert arms["W"]["n"] == arms["P_rank"]["n"] == 2
    assert arms["L_all"]["false"] == [["a", "side"], ["b", "side"]]
    assert arms["L"]["empty"] == [["b", 1], ["b", 2]]
    assert result["changes"]["P"]["stable"]["added"] == result["recovered"]


def test_one_early_hit_is_not_a_stable_miss():
    choices, truth, rows = setup_ballots()
    choices["a"]["P1"] = ["cart", "front"]
    result = evaluate(choices, truth, rows)
    assert result["recovered"] == [["b", "pay"]]
    assert not result["advance"]


def test_two_cases_with_same_service_are_insufficient():
    choices, truth, rows = setup_ballots()
    truth["b"] = {"cart": "cpu"}
    rows["b"][1]["service"] = "cart"
    choices["b"]["W1"] = choices["b"]["W2"] = ["cart"]
    checks = evaluate(choices, truth, rows)["checks"]
    assert checks["two_cases"] and not checks["two_services"]


def test_missing_other_even_when_both_controls_missed_it():
    choices, truth, rows = setup_ballots()
    for arm in "LPW":
        choices["a"][arm + "1"] = ["cart"] if arm == "W" else []
    result = evaluate(choices, truth, rows)
    assert result["other_missing"] == [["a", "front"]]
    assert result["checks"]["retain_true"] and not result["checks"]["retain_other"]


def test_single_loss_and_stable_false_positive():
    choices, truth, rows = setup_ballots()
    choices["a"].update(W1=["cart", "z"], W2=["cart", "z", "front"])
    result = evaluate(choices, truth, rows)
    changed = result["changes"]["L"]
    assert changed["each"]["lost"] == [["a", 1, "front"]]
    assert changed["stable"]["lost"] == [["a", "front"]]
    assert changed["stable"]["extra"] == [["a", "z"]]
    assert not result["checks"]["no_new_false"]
    assert not result["checks"]["retain_true"]


def test_missing_answer_blocks_advance_without_credit():
    choices, truth, rows = setup_ballots()
    choices["b"]["P2"] = None
    result = evaluate(choices, truth, rows)
    assert result["arms"]["P_rank"]["invalid"] == [["b", 2]]
    assert result["recovered"] == [["a", "cart"]]
    assert ["b", "pay"] not in result["changes"]["P"]["stable"]["added"]
    assert not result["advance"]


def test_budget_uses_new_names_including_replacements_and_skips_base():
    choices, truth, rows = setup_ballots()
    choices["a"]["L1"] = ["front", "old"]
    rows["a"] = [
        counter("front", 1, 1),
        counter("z", 1, 3),
        counter("cart", 2, 6),
        counter("no", None, None),
        counter("zero", 0, 2),
    ]
    result = evaluate(choices, truth, rows)
    assert result["arms"]["L_rank"]["picks"]["a"][0] == ["cart", "front", "old"]
    assert result["arms"]["L_all"]["picks"]["a"][0] == ["cart", "front", "old", "z"]


def test_short_rank_only_and_all_positive_tie():
    choices, truth, rows = setup_ballots()
    choices["b"]["W1"] = ["pay", "other", "more"]
    result = evaluate(choices, truth, rows)
    assert result["arms"]["P_rank"]["short"] == [["b", 1]]
    assert result["arms"]["P_rank"]["picks"]["b"][0] == ["pay", "side"]
    assert result["advance"]
    choices["b"]["W1"] = ["pay"]
    for case in rows:
        rows[case] = rows[case][1:]
    result = evaluate(choices, truth, rows)
    assert not result["checks"]["beats_P_all"]
    assert not result["advance"]
