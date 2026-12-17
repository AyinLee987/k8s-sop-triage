"""Synthetic rows only. No cross-capture lookup or independently inferred labels."""

from copy import deepcopy

import pytest

from triage.quote_grouped import pack, unpack

BASE = {
    "page": "all",
    "bound": True,
    "single": True,
    "tap": 1,
    "caller": "Unimplemented",
    "registered": "shippingservice",
    "intercepted": None,
    "handled": None,
    "method_return": None,
    "dispatch_return": None,
    "inner_client": None,
}


def _row(request, **fields):
    return {"request": request, **BASE, **fields}


def _group(*members, **fields):
    return {"requests": list(members), **BASE, **fields}


def test_first_seen_groups_preserve_member_order_and_one_based_source_references():
    ids = ["a", "b", "c", "d", "e"]
    yes = {"method_return": "Unimplemented", "dispatch_return": "OK", "inner_client": "OK"}
    no = {"registered": "paymentservice", "intercepted": 0, "handled": 0}
    rows = [_row("c", **yes), _row("e", **no), _row("a", **yes), _row("d"), _row("b", **no)]
    rows[2] = dict(reversed(rows[2].items()))
    original = {"rows": rows}
    before = deepcopy((ids, original))
    grouped = pack(ids, original)
    expected = {"rows": [_group("c", "a", **yes), _group("e", "b", **no), _group("d")]}
    assert grouped == expected
    result, refs = unpack(ids, grouped)
    assert result == {"rows": [rows[2], rows[4], rows[0], rows[3], rows[1]]}
    assert refs == {"a": (1, 2), "b": (2, 2), "c": (1, 1), "d": (3, 1), "e": (2, 1)}
    assert grouped == expected and (ids, original) == before
    result["rows"][0]["tap"] = 0
    assert result["rows"][2]["tap"] == 1 and grouped == expected
    grouped["rows"][0]["requests"].clear()
    assert (ids, original) == before and refs["a"] == (1, 2)


def test_any_distinct_observation_stays_separate_including_zero_and_unobserved():
    variations = [
        {},
        {"intercepted": 0},
        {"handled": 0},
        {"registered": None},
        {"method_return": "OK"},
        {"dispatch_return": "OK"},
        {"inner_client": "OK"},
        {"inner_client": "Unimplemented"},
    ]
    ids = [f"req_{i}" for i in range(len(variations))]
    result = {"rows": [_row(k, **v) for k, v in zip(ids, variations, strict=True)]}
    grouped = pack(ids, result)
    assert grouped == {"rows": [_group(k, **v) for k, v in zip(ids, variations, strict=True)]}
    assert unpack(ids, grouped) == (result, {k: (i, 1) for i, k in enumerate(ids, 1)})


@pytest.mark.parametrize("count", [1, 64])
def test_identical_observations_can_use_one_group_at_batch_boundaries(count):
    ids = [f"R{i:03}" + "x" * 124 for i in range(count)]
    grouped = pack(ids, {"rows": [_row(k) for k in reversed(ids)]})
    assert grouped == {"rows": [_group(*reversed(ids))]}
    result, refs = unpack(ids, grouped)
    assert result == {"rows": [_row(k) for k in ids]}
    assert refs == {k: (1, count - i) for i, k in enumerate(ids)}


def _reject(operation, ids, payload):
    before = deepcopy((ids, payload))
    with pytest.raises(ValueError) as error:
        operation(ids, payload)
    assert "private" not in str(error.value)
    assert (ids, payload) == before


@pytest.mark.parametrize(
    "ids",
    [
        None,
        (),
        ("a",),
        "a",
        [],
        ["a", "a"],
        [0],
        [[]],
        [""],
        ["a b"],
        ["a\n"],
        ["_a"],
        ["-a"],
        ["private.1"],
        ["a" * 129],
        [str(i) for i in range(65)],
    ],
)
def test_exact_id_syntax_and_batch_limits_apply_even_if_echoed_back(ids):
    values = ids if isinstance(ids, (list, tuple)) else ["a"]
    _reject(pack, ids, {"rows": [_row(k) for k in values]})
    _reject(unpack, ids, {"rows": [_group(*values)]})


@pytest.mark.parametrize("operation", [pack, unpack])
def test_strict_envelope_and_all_required_fields(operation):
    valid = _row("a") if operation is pack else _group("a")
    for bad in [
        None,
        [],
        {1: []},
        {},
        {"rows": ()},
        {"rows": []},
        {"rows": [None]},
        {"rows": [valid], "extra": 1},
    ]:
        _reject(operation, ["a"], bad)
    for key in valid:
        _reject(operation, ["a"], {"rows": [{k: v for k, v in valid.items() if k != key}]})


@pytest.mark.parametrize(
    "damage",
    [
        {"case": "private-label"},
        {"page": "returns"},
        {"bound": 1},
        {"single": False},
        {"tap": True},
        {"caller": "OK"},
        {"registered": "private-peer"},
        {"intercepted": False},
        {"handled": 0.0},
        {"inner_client": []},
        {"dispatch_return": "private-error"},
        {"handled": 0, "method_return": "OK"},
        {"registered": "paymentservice", "intercepted": 1},
    ],
)
def test_validate_every_row_before_grouping_or_expanding(damage):
    ids = ["a", "b"]
    _reject(pack, ids, {"rows": [_row("a"), _row("b", **damage)]})
    _reject(unpack, ids, {"rows": [_group("a"), _group("b", **damage)]})


def test_exact_coverage_and_no_mixed_formats_or_duplicate_groups():
    ids = ["a", "b"]
    for rows in [
        [_row("a")],
        [_row("a"), _row("a", handled=0)],
        [_row("a"), _row("private-other")],
        [_row("a"), _row("b"), _row("private-other")],
        [_row("a"), _row("b", requests=["b"])],
    ]:
        _reject(pack, ids, {"rows": rows})
    for rows in [
        [_group("a")],
        [_group("a", "a")],
        [_group("a"), _group("a", handled=0)],
        [_group("a", "private-other")],
        [_group("a", "b", "private-other")],
        [_group("a", "b", request="a")],
        [_group(), _group("a", "b", handled=0)],
        [_group("a"), dict(reversed(_group("b").items()))],
        [{**_group("a", "b"), "requests": ("a", "b")}],
        [{**_group("a", "b"), "requests": ["a", []]}],
    ]:
        _reject(unpack, ids, {"rows": rows})
