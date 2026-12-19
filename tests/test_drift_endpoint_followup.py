"""Synthetic EndpointSlice replies at the actual pre-choice boundary."""

from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_drift_verified_prompt import _boundaries
from test_endpoint_port_fields import page
from test_endpoint_query import ADDRESS, BAD_IP, IP, ITERATE, OK, query
from test_endpoint_retry import BOTH, GUARDED
from test_tool_localization_query import _raw

from triage import drift_prompt


def _bad():
    return query(IP, err=BAD_IP)


def _both():
    return query(BOTH.replace("p:.ports", "p:[.ports[]|.port]"), err=BAD_IP)


def _drive(*batches, reverse=False):
    h = _raw(*batches)["messages"]
    if reverse:
        n = len(batches[-1])
        h[-1 - n : -1] = reversed(h[-1 - n : -1])
    yield from _boundaries(h)


def _seen(o, h, compacted=False):
    initial = deepcopy((o.first_verified, o.current, h))
    seen = o.first_endpoint_followup(h, compacted=compacted)
    assert initial == (o.first_verified, o.current, h)
    return seen


def test_successful_request_can_still_have_an_unverified_field_and_no_new_error():
    drive = _drive([_both()], [query(ADDRESS, OK)], [query(ADDRESS, OK)])
    o, h, _ = next(drive)
    assert _seen(o, h) == {"through_turn": 1, "pages": []}
    o, h, old = next(drive)
    assert old is None
    first = _seen(o, h)
    assert first["through_turn"] == 2
    [p] = first["pages"]
    assert p["issued"] == 2 and p["fields"] == ["addresses"] and p["missing"] == ["port_number"]
    assert p["origins"] == [{"turn": 1, "issued": 1, "kind": "address_index"}]
    p["fields"].clear()
    o.first_verified[0]["issued"] = 99
    o.current.clear()
    assert _seen(o, h)["pages"][0]["fields"] == ["addresses"]
    o, h, _ = next(drive)
    assert not _seen(o, h)["pages"]


@pytest.mark.parametrize("reverse", [True, False])
def test_same_batch_ties_by_issued_id_never_cross_replies(reverse):
    drive = _drive([_bad(), _bad()], [query(ADDRESS, OK), query(ADDRESS, OK)], reverse=reverse)
    next(drive)
    o, h, _ = next(drive)
    assert _seen(o, h[:-1]) is None
    result = _seen(o, h)
    assert [p["issued"] for p in result["pages"]] == [3, 4]
    for p in result["pages"]:
        assert [v["issued"] for v in p["origins"]] == [1, 2]
        assert p["fields"] == ["addresses"] and not p["missing"]


def test_an_earlier_first_problem_is_not_replaced_by_a_later_error():
    for o, h, _ in _drive([_time()], [_bad()], [query(ADDRESS, OK)]):
        assert not _seen(o, h)["pages"]


@pytest.mark.parametrize("earlier", [True, False])
def test_already_complete_page_is_not_a_response_to_the_error(earlier):
    ok = query(ADDRESS, OK)
    start = [[ok], [_bad()]] if earlier else [[_bad(), ok]]
    for o, h, _ in _drive(*start, [query(ADDRESS, OK)]):
        assert not _seen(o, h)["pages"]


@pytest.mark.parametrize(
    "damage",
    [
        "id",
        "name",
        "status",
        "echo",
        "marker",
        "unknown",
        "old",
        "duplicate",
        "count",
        "compacted",
        "missing",
    ],
)
def test_fail_closed_or_no_evidence_at_a_bad_boundary(damage):
    drive = _drive([_bad()], [query(ADDRESS, OK)])
    next(drive)
    o, h, _ = next(drive)
    assert _seen(o, h)["pages"]
    if damage == "id":
        h[-1]["tool_call_id"] = "bad"
    elif damage == "echo":
        h[-1]["content"] = h[-1]["content"].replace(ADDRESS, IP, 1)
    elif damage == "name":
        h[-1]["name"] = "wrong"
    elif damage == "status":
        h[-1]["status"] = "error"
    elif damage == "marker":
        h[-1]["content"] += drift_prompt._VERIFIED
    elif damage == "unknown":
        h[-1]["untrusted"] = True
    elif damage == "old":
        h[-3]["content"] += " "
    elif damage == "duplicate":
        h.append(h[-1])
    elif damage == "count":
        h[-1]["token_count"] = False
    elif damage == "missing":
        h.pop()
    result = _seen(o, h, damage == "compacted")
    assert result is None or not result["pages"]


def _full():
    expr = ADDRESS.replace("{ready:", "{p:[.ports[]?|.port],ready:")
    return query(expr, [{**OK[0], "p": [8080]}])


@pytest.mark.parametrize("reverse", [False, True])
def test_full_sibling_displaces_a_partial_current_page(reverse):
    drive = _drive([_both()], [query(ADDRESS, OK), _full()], reverse=reverse)
    next(drive)
    o, h, _ = next(drive)
    [row] = _seen(o, h)["pages"]
    assert row["issued"] == 3
    assert row["fields"] == ["addresses", "port_number"] and row["missing"] == []


def test_later_complete_page_cannot_change_the_earlier_snapshot():
    drive = _drive([_both()], [query(ADDRESS, OK)], [_full()], [query(ADDRESS, OK)])
    next(drive)
    o, h, _ = next(drive)
    earlier = _seen(o, h)
    o, h, _ = next(drive)
    assert _seen(o, h)["pages"][0]["missing"] == []
    assert earlier["pages"][0]["missing"] == ["port_number"]
    o, h, _ = next(drive)
    assert _seen(o, h)["pages"] == []


@pytest.mark.parametrize("field", ["field_selector", "label_selector", "namespace"])
def test_other_scope_cannot_validate_a_page(field):
    other = query(ADDRESS, OK)
    other["result"]["params"][field] = "app=pay" if field != "namespace" else "other"
    drive = _drive([_bad()], [other])
    next(drive)
    o, h, _ = next(drive)
    assert _seen(o, h)["pages"] == []


def test_port_error_preserves_the_requested_address_target():
    drive = _drive([query(GUARDED, err=ITERATE)], [page(".port", [8080])])
    next(drive)
    o, h, _ = next(drive)
    assert o.first_verified[0]["kind"] == "nested_port_iteration"
    [row] = _seen(o, h)["pages"]
    assert row["origins"][0]["kind"] == "nested_port_iteration"
    assert row["fields"] == ["port_number"] and row["missing"] == ["addresses"]


def test_address_and_port_pages_are_independent():
    drive = _drive([_both()], [query(ADDRESS, OK), page(".port", [8080])])
    next(drive)
    o, h, _ = next(drive)
    assert [(p["fields"], p["missing"]) for p in _seen(o, h)["pages"]] == [
        (["addresses"], ["port_number"]),
        (["port_number"], ["addresses"]),
    ]
