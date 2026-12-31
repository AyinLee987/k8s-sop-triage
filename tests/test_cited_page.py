import pytest

from scripts import cited_page as c


def test_variants_change_one_whole_receipt_and_preserve_numbers():
    pages = [{"号": i} for i in range(1, 7)]
    outputs = c.render(pages, 2, 5, 3)
    assert {k: [t["号"] for t in v] for k, v in outputs.items()} == {
        "E": [1, 2],
        "A": [1, 2, 5],
        "B": [1, 2, 3],
        "L": [1, 2, 3, 4, 5, 6],
        "C": [1, 2, 3, 4, 6],
        "D": [1, 2, 4, 5, 6],
    }
    with pytest.raises(ValueError):
        c.render(pages, 2, 2, 3)


def test_same_service_before_length_then_break_ties_by_request():
    a = {"service": "x", "containers": ["server"], "n": 5, "chars": 200}
    b = {**a, "n": 9, "chars": 10}
    d = {**a, "n": 1, "service": "y"}
    e = {**a, "n": 8, "containers": ["other"]}
    assert c.control_for(a, [b, d, e]) == (b, 0)
    assert c.control_for(a, [d, e]) == (e, 1)
    assert c.control_for(a, [{**d, "n": 3}, d]) == (d, 2)
    with pytest.raises(ValueError):
        c.control_for(a, [])


def test_two_sealed_stages_rebalance_first_position():
    plan = c.verified()
    for stage, names in c.ARMS.items():
        for k, case in plan["cases"].items():
            codes = [code for name, code in plan["jobs"][stage].values() if name == k]
            assert set(codes) == {a + str(i) for i in range(1, 5) for a in names}
            assert {x[0] for x in codes[:: len(names)]} == set(names)
            assert case["grade"] == 2
            assert case["cited"]["n"] not in case["usable"]["C"]
            assert case["control"]["n"] not in case["usable"]["D"]
            assert case["cited"]["n"] in case["usable"]["A"]
            assert case["cited"]["n"] not in case["usable"]["B"]
