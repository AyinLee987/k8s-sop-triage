from copy import deepcopy

import pytest

from scripts import joint_receipts_result as res


def test_reference_list_and_calls_for_all_five_arms():
    x = res.verified()
    assert len(x["refs"]) == x["cost"]["calls"] == 40
    for letter, row in x["scores"]["arms"].items():
        assert row["valid"] + row["invalid"] == 8
        assert sum(row["halves"]) == row["exact"]
        assert set(map(int, row["all_refs"])).isdisjoint(
            res.s.verified()["omitted"][letter]
        )


def test_disallow_reference_to_deleted_page_even_if_originally_valid():
    data = deepcopy(res.verified()["block"])
    j = next(
        key for key, (_, code) in data["part"]["jobs"].items() if code.startswith("N")
    )
    entry = data["part"]["records"][j]
    entry["issue"] = ""
    entry["marks"] = {"refs": {res.s.TARGET: 14}, "sha": "a" * 64}
    with pytest.raises(ValueError):
        res.assemble(data)
