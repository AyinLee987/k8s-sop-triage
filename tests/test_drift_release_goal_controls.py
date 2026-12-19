"""Each synthetic edit changes exactly one value in a single object."""

from copy import deepcopy

import pytest

from scripts import release_goal_controls as lab


def test_change_one_literal_only():
    base = lab._objects(None)
    for change in lab._GOALS:
        changed = lab._objects(change)
        assert changed != base and changed[1] == base[1]
        if change == "revision":
            changed[0]["metadata"]["annotations"][lab.fixtures._KEY] = "17"
        else:
            changed[0]["spec"]["template"]["spec"]["containers"][0]["image"] = "demo:v0"
        assert changed == base


def test_fixed_input_only_and_no_target_name_drift():
    with pytest.raises(KeyError):
        lab._args("other")
    with pytest.raises(ValueError):
        lab._objects("other")
    rows = [{"n": "cart-blue", "x": "17"}, {"n": "cart-green", "x": "19"}]
    changed = deepcopy(rows)
    assert not lab._changes(rows, changed)
    changed[0]["x"] = "18"
    assert lab._changes(rows, changed)
    changed[1]["x"] = "20"
    with pytest.raises(ValueError):
        lab._changes(rows, changed)
