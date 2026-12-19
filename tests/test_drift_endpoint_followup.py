"""Synthetic EndpointSlice replies at the actual pre-choice boundary."""

from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_drift_verified_prompt import _boundaries
from test_endpoint_port_fields import page
from test_endpoint_query import ADDRESS, BAD_IP, IP, ITERATE, OK, query
from test_endpoint_retry import BOTH, GUARDED
from test_tool_localization_query import _raw

from scripts import drift_prompt_replay as lab
from triage import decision_drift, drift_prompt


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


def _temporary(o, h, budget=1024, enabled=True):
    snapshot = deepcopy((h, o.first_verified, o.current))
    copy = o.next_verified_input(h, compacted=False, max_added_bytes=budget, endpoint_followup=enabled)
    assert snapshot == (h, o.first_verified, o.current)
    return copy


def _tail(old, new):
    assert new["content"].startswith(old["content"])
    return new["content"][len(old["content"]) :]


def test_temporary_prompt_at_second_batch_only_and_no_hidden_text():
    drive = _drive([_both()], [query(ADDRESS, OK)], [query(ADDRESS, OK)])
    o, h, old = next(drive)
    assert old == _temporary(o, h)
    o, h, old = next(drive)
    assert old is None
    h[-1]["token_count"] = 121
    copy = _temporary(o, h)
    text = _tail(h[-1], copy[-1])
    assert "第 1 轮 #1" in text and "后查 #2 本页可核实地址" in text
    assert "仅凭本页无法核实端口号" in text
    assert all(x not in text for x in ("private", "boutique", "jq_expr", "tool_call", "metadata", "8080"))
    assert "token_count" not in copy[-1] and copy[:-1] == h[:-1]
    assert _temporary(o, h, len(text.encode())) == copy
    assert _temporary(o, h, len(text.encode()) - 1) is None
    assert _temporary(o, h, enabled=1) is None
    assert _temporary(o, copy) is None
    assert o.next_verified_input(h, compacted=True, max_added_bytes=1024, endpoint_followup=True) is None
    copy[0].clear()
    assert _temporary(o, h)[0]
    o, h, old = next(drive)
    assert _temporary(o, h) == old is None


@pytest.mark.parametrize("value", [False, True, 0, -1, 1.0, "1024", None])
def test_no_authorized_byte_budget(value):
    drive = _drive([_both()], [query(ADDRESS, OK)])
    next(drive)
    o, h, _ = next(drive)
    assert _temporary(o, h, value) is None


def test_two_origins_one_update_and_ignore_mutated_display():
    drive = _drive([_bad(), _bad()], [query(ADDRESS, OK)])
    next(drive)
    o, h, _ = next(drive)
    fake = _seen(o, h)
    fake["pages"][0]["origins"][0]["issued"] = 999
    text = _tail(h[-1], _temporary(o, h)[-1])
    assert "#1 " in text and "#2 " in text and text.count("后查 #3") == 1
    assert "999" not in text
    assert "ready 列名不能证明" in text


@pytest.mark.parametrize("reverse", [True, False])
def test_partial_notes_are_atomic_and_never_displace_existing_error(reverse):
    drive = _drive([_both()], [query(ADDRESS, OK), _time(), page(".port", [8080])], reverse=reverse)
    next(drive)
    o, h, old = next(drive)
    copy = _temporary(o, h)
    tails = [_tail(a, b) for a, b in zip(h, copy, strict=True) if a != b]
    total = sum(len(s.encode()) for s in tails)
    assert len(tails) == 3
    assert _temporary(o, h, total - 1) == old and old
    assert _temporary(o, h, total) == copy


def test_replay_oracle_retains_intermediate_partial_before_final_full_evidence():
    h = _raw([_both()], [query(ADDRESS, OK)], [_full()], [query(ADDRESS, OK)])["messages"]
    report = decision_drift.locate(h, compacted=False)
    plan = lab._plan(report, verified=True)
    lab._include_endpoints(plan, h, report)
    assert sorted(plan) == [2, 3, 4]
    numbers = {r["id"]: i for i, r in enumerate((r for m in h for r in m.get("tool_calls") or []), 1)}
    for turn, (o, rows, old) in enumerate(_boundaries(h), 2):
        observed = _temporary(o, rows) or rows
        lab._verify_input(rows, observed, numbers, plan.get(turn, {}))
        if turn in (3, 4):
            with pytest.raises(ValueError):
                lab._verify_input(rows, old or rows, numbers, plan[turn])
            with pytest.raises(ValueError):
                lab._verify_input(rows, observed, numbers, {})


def test_address_and_port_pages_are_independent():
    drive = _drive([_both()], [query(ADDRESS, OK), page(".port", [8080])])
    next(drive)
    o, h, _ = next(drive)
    assert [(p["fields"], p["missing"]) for p in _seen(o, h)["pages"]] == [
        (["addresses"], ["port_number"]),
        (["port_number"], ["addresses"]),
    ]
