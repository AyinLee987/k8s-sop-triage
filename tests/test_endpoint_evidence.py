"""Independent controls for per-member facts from a linked synthetic jq response."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import BAD_IP, IP, query
from test_endpoint_retry import _record
from test_query_visibility import PRIVATE
from test_trajectory_cost import SECRET

from scripts import endpoint_evidence_review as review
from triage import endpoint_evidence as evidence

TARGET = ("http", "TCP", 8080)
PORT = {"name": TARGET[0], "protocol": TARGET[1], "port": TARGET[2]}
OTHER = {"name": "metrics", "protocol": "TCP", "port": 9090}
MEMBERS = ".items[]|{e:[.endpoints[]?|{a:.addresses,r:.conditions.ready}],p:.ports}"
READY = {"a": [PRIVATE], "r": True}
WAITING = {"a": ["elsewhere"], "r": False}
ONE = {"e": [READY], "p": [PORT]}


def _pair(rows, expr=MEMBERS, **kwargs):
    call = query(expr, rows, **kwargs)
    return call["result"]["params"], json.loads(call["result"]["data"])


def _summary(*rows, expr=MEMBERS, target=TARGET):
    params, data = _pair(rows, expr)
    snapshot = deepcopy((params, data))
    out = evidence.summarize(params, data, target=target)
    assert snapshot == (params, data)
    if out is not None:
        assert all(type(v) is int and v >= 0 for v in out.values())
        assert not any(x in json.dumps(out) for x in (PRIVATE, SECRET, "8080", "http", ".items", "TCP"))
        assert out["ready_addressed"] <= out["ready_true"] <= out["member_rows"]
        assert out["joint_ready"] <= out["joint_rows"] <= out["addressed_members"] <= out["address_entries"]
        if target:
            assert out["ready_addressed"] == sum(
                out[k] for k in ("target_ready", "target_other", "target_unresolved")
            )
    return out


def test_same_totals_do_not_establish_same_port_readiness():
    aligned = _summary(ONE, {"e": [WAITING], "p": [OTHER]})
    swapped = _summary({"e": [WAITING], "p": [PORT]}, {"e": [READY], "p": [OTHER]})
    assert aligned == {
        "slice_rows": 2,
        "slices_with_ports": 2,
        "member_rows": 2,
        "addressed_members": 2,
        "address_entries": 2,
        "ready_true": 1,
        "ready_false": 1,
        "ready_addressed": 1,
        "joint_rows": 2,
        "joint_ready": 1,
        "target_ready": 1,
        "target_other": 0,
        "target_unresolved": 0,
    }
    assert swapped == aligned | {"target_ready": 0, "target_other": 1}


def test_joint_count_is_per_member_even_with_several_addresses_or_ports():
    a = READY | {"a": ["one", "two", "two"]}
    row = {"e": [a, WAITING, READY | {"a": []}], "p": [PORT, PORT, OTHER]}
    out = _summary(row)
    assert out["joint_rows"] == 2 and out["joint_ready"] == out["target_ready"] == 1
    assert out["address_entries"] == 4 and out["ready_true"] == 2
    assert _summary(row, row) == {k: 2 * v for k, v in out.items()}  # Occurrences, not distinct targets.


def test_never_combine_the_address_of_one_member_with_the_flag_of_another():
    out = _summary(ONE | {"e": [{"a": [], "r": True}, WAITING]})
    assert out["ready_true"] == 1 and out["address_entries"] == 1 and out["joint_rows"] == 1
    assert out["target_ready"] == out["joint_ready"] == out["ready_addressed"] == 0


@pytest.mark.parametrize("value", [None, "true", "false", 0, 1, [], False, True])
def test_only_explicit_booleans_establish_readiness(value):
    out = _summary(ONE | {"e": [READY | {"r": value}]})
    assert out["ready_true"] == out["joint_ready"] == int(value is True)
    assert out["ready_false"] == int(value is False)
    assert out["joint_rows"] == int(type(value) is bool)
    assert out["address_entries"] == 1 and out["slices_with_ports"] == 1


@pytest.mark.parametrize(
    "condition", [None, {}, {"Ready": True}, {"ready": 1}, {"ready": False}, {"ready": True}]
)
def test_duplicate_boolean_sources_must_agree(condition):
    expr = MEMBERS.replace("r:.conditions.ready", "c:.conditions,r:.conditions.ready")
    out = _summary(ONE | {"e": [READY | {"c": condition}]}, expr=expr)
    assert out["ready_true"] == int(isinstance(condition, dict) and condition.get("ready") is True)
    assert out["ready_false"] == 0


@pytest.mark.parametrize(
    "addresses", [[], None, "", False, ["x", " "], ["x", {}], [None], "abc", {"ip": "abc"}]
)
def test_reject_an_invalid_address_array_without_discarding_other_facts(addresses):
    out = _summary(ONE | {"e": [READY | {"a": addresses}]})
    assert out["address_entries"] == out["joint_rows"] == out["target_ready"] == 0
    assert out["slices_with_ports"] == out["ready_true"] == 1


@pytest.mark.parametrize(
    "ports",
    [
        [],
        None,
        [None],
        [{}],
        ["8080"],
        [PORT, {"port": None}],
        [{"port": True}],
        [{"port": 0}],
        [{"port": 65536}],
    ],
)
def test_incomplete_number_list_cannot_supply_a_port_witness(ports):
    out = _summary(ONE | {"p": ports})
    assert out["slices_with_ports"] == out["joint_rows"] == out["target_ready"] == 0
    assert out["target_unresolved"] == out["ready_addressed"] == 1


@pytest.mark.parametrize(
    "port", [{"port": 8080}, PORT | {"protocol": None}, PORT | {"name": ""}, PORT | {"name": 1}]
)
def test_numeric_port_coverage_does_not_imply_named_port_coverage(port):
    out = _summary(ONE | {"p": [port]})
    assert out["joint_ready"] == 1 and out["target_unresolved"] == 1
    assert out["target_ready"] == out["target_other"] == 0


def test_no_splicing_across_port_entries_in_the_same_slice():
    ports = [PORT | {"protocol": "UDP"}, PORT | {"name": "admin"}, PORT | {"port": 9999}]
    out = _summary(ONE | {"p": ports})
    assert out["joint_ready"] == out["target_other"] == 1 and out["target_ready"] == 0


def test_port_aliases_and_conditions_can_be_recovered_by_source():
    expr = MEMBERS.replace("p:.ports", "p:[.ports[]?|{x:.port,y:.port,z:.name,a:.protocol}]").replace(
        ".conditions.ready", ".conditions"
    )
    row = {"p": [{"x": 8080, "y": 8080, "z": "http", "a": "TCP"}], "e": [READY | {"r": {"ready": True}}]}
    assert _summary(row, expr=expr)["target_ready"] == 1
    row["p"][0]["y"] = 9090
    assert _summary(row, expr=expr)["slices_with_ports"] == 0


def test_a_list_of_numbers_has_no_protocol_or_name():
    expr = MEMBERS.replace("p:.ports", "p:[.ports[]?|.port]")
    out = _summary(ONE | {"p": [8080]}, expr=expr)
    assert out["joint_ready"] == out["target_unresolved"] == 1


def test_keep_independent_lists_separate_even_if_lengths_and_names_look_right():
    expr = ".items[]|{ready:[.endpoints[]?.addresses[]?],r:[.endpoints[]?.conditions.ready],p:.ports}"
    out = _summary({"ready": [PRIVATE], "r": [True], "p": [PORT]}, expr=expr)
    assert out["address_entries"] == out["slices_with_ports"] == 1
    assert out["ready_true"] == out["joint_rows"] == out["member_rows"] == 0


def test_no_nested_port_fallback_or_inference_from_ready_alias():
    expr = ".items[]|{e:[.endpoints[]?|{ready:.addresses,r:.conditions.ready,p:.ports}]}"
    row = {"e": [{"ready": [PRIVATE], "r": True, "p": [PORT]}]}
    out = _summary(row, expr=expr)
    assert out["ready_addressed"] == 1 and out["joint_rows"] == 0 and out["target_unresolved"] == 1


@pytest.mark.parametrize(
    "expr,rows",
    [
        (MEMBERS.replace("|{", '|select(.metadata.name=="example")|{', 1), []),
        ("[" + MEMBERS.replace("|{", '|select(.metadata.name=="example")|{', 1) + "]", [[]]),
        (MEMBERS, [{"e": [], "p": [PORT]}]),
    ],
)
def test_empty_or_no_members_is_not_a_positive_witness(expr, rows):
    out = _summary(*rows, expr=expr)
    assert out["member_rows"] == out["joint_rows"] == out["target_ready"] == 0


@pytest.mark.parametrize(
    "row", [{}, {**ONE, "extra": 0}, {"e": [{"a": ["x"]}], "p": [PORT]}, ONE | {"e": None}, ONE | {"e": [1]}]
)
def test_partial_objects_are_not_verified(row):
    assert _summary(row) is None


@pytest.mark.parametrize(
    "target",
    ["http", ("", "TCP", 8080), ("n", 0, 8080), ("n", "TCP", True), ("n", "TCP", 0), ("a", "b", 65536), []],
)
def test_reject_invalid_targets(target):
    with pytest.raises(ValueError):
        _summary(ONE, target=target)


@pytest.mark.parametrize(
    "invalid",
    ["version", "kind", "scope", "notes", "error", "wrapped", "shape", "projection", "length", "duplicates"],
)
def test_no_evidence_from_malformed_or_out_of_scope_sources(invalid):
    params, data = _pair([ONE])
    if invalid == "version":
        data["scope"]["api_version"] = "v1"
    elif invalid == "kind":
        params["kind"] = data["scope"]["resource"] = "endpoints"
    elif invalid == "scope":
        data["scope"]["namespace"] = "different"
    elif invalid == "notes":
        data["notes"] = ["partial"]
    elif invalid == "error":
        data["stderr"] = BAD_IP
    elif invalid == "wrapped":
        params["jq_expr"] = "[" + MEMBERS + "]"
    elif invalid == "shape":
        params["jq_expr"] = IP
    elif invalid == "projection":
        params["jq_expr"] = ".items[]|.endpoints[0]"
    elif invalid == "length":
        params["jq_expr"] = MEMBERS.replace("{e:", "{n:(.endpoints|length),e:")
        data["results"][0]["n"] = 0
    else:
        data = json.dumps(data).replace('"r": true', '"r": false, "r": true')
    assert evidence.summarize(params, data) is None


def test_audit_reports_only_visible_facts_and_separate_denominators():
    raw = _record(
        [query(MEMBERS, [ONE]), query(".items[]|.metadata.name", [PRIVATE])],
        [query(IP, err=BAD_IP)],
        [query(MEMBERS)],
        [query(MEMBERS, [ONE], kind="other")],
    )
    before = deepcopy(raw)
    rows = review.audit(raw)
    assert raw == before
    assert len(rows) == 4 and rows[0]["counts"]["joint_ready"] == 1
    assert all("counts" not in r for r in rows[1:])
    assert "target_ready" not in rows[0]["counts"]
    totals = review.summarize({"test": rows})
    assert totals["counts"] == {"slice_requests": 4, "nonempty": 2, "not_assessed": 1, "assessed": 1}
    assert totals["replies_with_evidence"]["joint_ready"] == 1
    assert all(
        secret not in json.dumps(rows)
        for secret in [PRIVATE, SECRET, MEMBERS, "http", "TCP", "8080", "jq_expr"]
    )
    raw["messages"][3]["content"] = PRIVATE
    assert sum(r["category"] == "unverified" for r in review.audit(raw)) == 1
