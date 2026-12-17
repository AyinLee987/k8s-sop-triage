"""An outer jq result is not proof of any IP, readiness, or a matching resource."""

import json
from copy import deepcopy

import pytest
from test_endpoint_dispatch import CORRECT, MEMBERS, SECOND
from test_endpoint_query import query
from test_tool_localization_query import _raw

from triage import field_evidence as evidence

_V4 = "192.0.2.9"
_V6 = "2001:db8::1"
_NESTED = MEMBERS.replace(".ip", "")
_FILTERED = (
    '.items[]|select(.metadata.name=="private-a")|{name:.metadata.name,peers:[.endpoints[].addresses[]]}'
)
_DIRECT = ".items[]|{name:.metadata.name,peers:[.endpoints[].addresses[]]}"
_OUT = {"state": "unverified"}


def _check(expr, rows, *, total=None, version="discovery.k8s.io/v1", kind="endpointslices"):
    item = query(expr, rows, version=version, kind=kind)
    result = item["result"]
    body = json.loads(result["data"])
    body["total_items_processed"] = len(rows) if total is None else total
    result["data"] = json.dumps(body)
    raw = _raw([item])
    messages = raw["messages"]
    (req,) = [r for m in messages for r in m.get("tool_calls") or ()]
    (reply,) = [m for m in messages if m["role"] == "tool"]
    before = deepcopy((req, reply))
    report = evidence.addresses(req, reply)
    assert (req, reply) == before
    assert all(marker not in repr(report) for marker in (_V4, _V6, "private", "ready", "peers", "jq_expr"))
    return report


def _row(nested, ips):
    if not nested:
        return {"peers": ips}
    return {"e": [{"a": ips, "ready": False}], "p": []}


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize(
    "lists,populated,state",
    [
        ([[]], 0, "missing"),
        ([[], []], 0, "missing"),
        ([[_V4], []], 1, "partial"),
        ([[], [_V6]], 1, "partial"),
        ([[_V4, _V6]], 1, "complete"),
        ([[_V4], [_V6]], 2, "complete"),
    ],
)
def test_count_slice_once_not_addresses_or_ready_members(nested, wrapped, lists, populated, state):
    rows = [_row(nested, ips) for ips in lists]
    expr = _NESTED if nested else CORRECT
    if wrapped:
        expr = "[" + expr + "]"
        rows = [rows]
    assert _check(expr, rows, total=len(lists)) == {
        "scope": "slices",
        "rows": len(lists),
        "populated": populated,
        "state": state,
    }


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(
    "value",
    [
        None,
        False,
        1,
        "",
        {},
        [0],
        [None],
        [True],
        [{}],
        ["none"],
        ["a.example.test"],
        ["192.0.2.300"],
        ["fe80::1%private"],
        [_V4, ""],
        [_V4, [_V6]],
        [_V4, " 192.0.2.10"],
    ],
)
def test_invalid_ip_is_not_credit_even_with_valid_sibling(nested, value):
    assert _check(_NESTED if nested else CORRECT, [_row(nested, [_V4]), _row(nested, value)]) == _OUT


@pytest.mark.parametrize(
    "expr,rows,options",
    [
        (CORRECT, [], {}),
        (CORRECT, [{"peers": [_V4]}], {"total": 2}),
        (CORRECT, [{"peers": [_V4]}], {"kind": "pods"}),
        (CORRECT, [{"peers": [_V4]}], {"version": "v1"}),
        (CORRECT, [{"peers": [_V4], "extra": True}], {}),
        (CORRECT.replace("peers", "Ready"), [{"Ready": [_V4]}], {}),
        (SECOND, [{"peers": [_V4]}], {}),
        (CORRECT, [[]], {}),
        ("[" + CORRECT + "]", [[]], {}),
        (_NESTED, [{"p": [], "e": [{"a": [_V4]}]}], {}),
        (_NESTED, [{"p": [], "e": [None]}], {}),
        (_NESTED, [{"p": [], "e": None}], {}),
        (_NESTED, [{"p": [], "e": [{"a": [_V4], "ready": True, "unexpected": 0}]}], {}),
        (_FILTERED, [{"name": "private-b", "peers": [_V4]}], {}),
        (_DIRECT, [{"name": "private-a", "peers": [_V4]}, {"name": "private-a", "peers": [_V6]}], {}),
    ],
)
def test_wrong_scope_or_shape_unsupported(expr, rows, options):
    assert _check(expr, rows, **options) == _OUT


def test_filtered_wrapped_empty_is_absent_and_empty_members_are_missing():
    assert _check("[" + _FILTERED + "]", [[]], total=2) == {
        "scope": "slices",
        "rows": 0,
        "populated": 0,
        "state": "absent",
    }
    assert _check(_NESTED, [{"p": [], "e": []}]) == {
        "scope": "slices",
        "rows": 1,
        "populated": 0,
        "state": "missing",
    }
