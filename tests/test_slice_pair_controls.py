"""Independent invariants for fixed EndpointSlice fixture controls."""

from copy import deepcopy

import pytest

from scripts import slice_pair_controls as lab


def test_per_slice_check_rejects_silent_swaps_even_when_each_value_set_matches():
    rows = lab._fixtures()
    base = lab.expected(rows["base"])
    swap = lab.expected(rows["swap"])
    assert base != swap
    for field in ("service", "addresses"):
        assert sorted(v[field] for v in base.values()) == sorted(v[field] for v in swap.values())
    assert lab.expected(rows["base"][::-1]) == base
    assert base["edge-a"] == {"service": "cart", "addresses": ["192.0.2.10", "192.0.2.11"]}
    assert swap["edge-a"]["service"] == "ship"


def test_reference_preserves_missing_label_empty_endpoint_and_duplicate_address():
    rows = lab._fixtures()
    missing = lab.expected(rows["missing"])
    assert missing["edge-a"]["service"] is None
    assert missing["edge-a"]["addresses"] == ["192.0.2.10", "192.0.2.11"]
    assert lab.expected(rows["empty"])["edge-b"] == {"service": "ship", "addresses": []}
    overlap = lab.expected(rows["overlap"])
    assert overlap["edge-c"]["addresses"] == overlap["edge-a"]["addresses"][:1]
    before, after = (lab.expected(rows[k]) for k in ("base", "tail"))
    assert before["edge-a"]["addresses"][:1] == after["edge-a"]["addresses"][:1]
    assert before["edge-a"] != after["edge-a"]


def test_response_names_are_unique_and_columns_must_all_exist():
    raw = {"results": [{"name": "edge-a", "service": "cart"}, {"name": "edge-b", "service": None}]}
    assert lab._rows(raw, ["service"]) == {"edge-a": {"service": "cart"}, "edge-b": {"service": None}}
    with pytest.raises(ValueError):
        lab._rows(raw, ["service", "addresses"])
    bad = deepcopy(raw)
    bad["results"][1]["name"] = "edge-a"
    with pytest.raises(ValueError):
        lab._rows(bad, ["service"])
    dup = lab._fixtures()["base"]
    with pytest.raises(ValueError):
        lab.expected(dup + dup[:1])
    with pytest.raises(ValueError):
        lab._join({"edge-a": {"service": "cart"}}, {"edge-b": {"addresses": []}})


def test_a_name_join_can_manufacture_a_combination_from_two_different_lists():
    rows = lab._fixtures()
    old = lab.expected(rows["base"])
    new = lab.expected(rows["swap"])
    new["edge-a"]["addresses"] = ["192.0.2.45"]
    projection1 = {k: {"service": v["service"]} for k, v in old.items()}
    projection2 = {k: {"addresses": v["addresses"]} for k, v in new.items()}
    result = lab._join(projection1, projection2)
    assert result["edge-a"] not in (old["edge-a"], new["edge-a"])
    assert result["edge-c"] == old["edge-c"] == new["edge-c"]
