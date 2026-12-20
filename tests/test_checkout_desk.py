from copy import deepcopy

import pytest

from experiments.business import checkout_desk as desk


def captures():
    return [desk.join.expected(*k) for k in desk.join.CASES]


@pytest.mark.parametrize("n", range(12))
def test_actual_opportunity_after_each_query(n):
    batch = captures()[n]
    original = deepcopy(batch)
    # A single order need not resolve the other immediately.
    for name, other in (("A", "B"), ("B", "A")):
        for scope in (False, True):
            assert desk.loss(batch, scope, (name,)) == "stop"
            assert desk.loss(batch, scope, (name, name)) == "2"
            assert desk.loss(batch, scope, (name, other)) == "-"
        assert desk.loss(batch, False, ("W", name)) == "1"
        assert desk.loss(batch, False, (name, "W")) == "2"
        assert desk.loss(batch, True, ("W", name)) == "-"
        assert desk.loss(batch, True, (name, "W")) == "-"
    assert desk.loss(batch, True, ("W",)) == ("-" if n % 6 >= 4 else "stop")
    assert desk.loss(batch, False, ("W",)) == "1"
    assert desk.loss(batch, False, ()) == "stop"
    assert batch == original


@pytest.mark.parametrize("i", (0, 1))
def test_exposed_sample_and_one_receipt_still_allow_the_opposite(i):
    for batch in captures():
        a = desk.inputs(batch, True, ("W",))
        b = desk.inputs(batch, False, ("W",))
        assert a.pop("complete") and b.pop("complete") is False and a == b
        other = desk.witness(batch, i)
        for seq in desk.plans(3):
            if ("A", "B")[i] in seq:
                continue
            assert desk.inputs(batch, False, seq) == desk.inputs(other, False, seq)
            assert desk.supported(batch, False, seq)[i] == "?"
        assert desk.supported(batch, False, ("A", "B"))[i] != desk.supported(other, False, ("A", "B"))[i]


def test_zero_to_three_queries_and_all_timing_layouts():
    totals = desk.audit(captures())
    assert totals["closed"]["checked"] == totals["sample"]["checked"] == 480
    assert totals["closed"]["loss"]["WW"] == {"1": 0, "2": 8, "-": 4}
    assert totals["sample"]["loss"]["WW"] == {"1": 12, "2": 0, "-": 0}


def test_no_unsupported_action_or_nonboolean_source():
    batch = captures()[0]
    for scope, seq in ((1, ("W",)), (False, ("Other",)), (True, ("A", "A", "A"))):
        with pytest.raises(ValueError):
            desk.loss(batch, scope, seq)
    with pytest.raises(ValueError):
        desk.audit(captures()[:-1])
