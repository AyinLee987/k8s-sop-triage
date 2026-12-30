import pytest

from scripts import monitor_page_supersets as m


def sample():
    # Lower cost, larger set. Entry 3 loses one completion from entry 2.
    return {2: (50, 11), 3: (42, 12), 4: (50, 13), 5: (65, 14)}, {
        "safe": True,
        "changes": [
            [2, 2, 0, [0, 1, 0, 0]],
            [3, 5, 0, [4, 0, 3, 2]],
            [4, 4, 0, [2, 2, 0, 0]],
            [5, 8, 0, [6, 5, 4, 0]],
        ],
    }


def test_policy_separates_size_from_coverage():
    costs, proof = sample()
    assert m.pick("preserve", 2, costs, proof) == 4
    assert m.pick("number", 2, costs, proof) == 3
    assert m.pick("uncapped", 2, costs, proof) == 5
    assert m.pick("empty", 2, costs, proof) == 2
    proof["safe"] = False
    assert all(m.pick(policy, 2, costs, proof) == 2 for policy in m.RULES)


def test_empty_stop_and_positive_tie():
    proof = {"safe": True, "changes": [[1, 0, 0, [0, 0]], [2, 2, 0, [2, 0]]]}
    page = {1: (5, 4), 2: (8, 9)}
    assert m.pick("preserve", 1, page, proof) is None
    assert m.pick("uncapped", 1, page, proof) == 2
    assert m.pick("preserve", 2, page, proof) == 2
    with pytest.raises(ValueError):
        m.pick("raw", 1, page, proof)


def test_verified_old_decisions():
    data = m.check()
    late = data["results"]["stats"]["late"]
    assert len(data["results"]["detail"]) == 96
    assert len(data["proof"]) == 32
    assert sum(len(p["changes"]) for *_, p in data["proof"]) == 87
    assert late["preserve"]["gained"] == 2 and late["preserve"]["broken"] == 0
    assert late["number"]["drops"] == 2 and late["number"]["broken"] == 1
    assert late["uncapped"]["gained"] == 0
    assert data["results"]["stats"]["early"]["preserve"]["gained"] == 0
    data["proof"][0][-1]["safe"] = False
    with pytest.raises(ValueError):
        m.derive(data["proof"])
