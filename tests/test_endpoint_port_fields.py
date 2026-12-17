"""Evidence of the requested port fields is stricter than a generic port check."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import BAD_IP, IP, ITERATE, REQUIRED, query
from test_tool_followup_ports import _ports, _proposal, _response
from test_tool_localization_query import _raw

from scripts import endpoint_groups_review as trial
from triage import endpoint_groups as eg


def need(fields):
    return REQUIRED.replace("| .port", "| " + fields)


def page(fields, items):
    expr = ".items[]|{p:[.ports[]?|" + fields + "]}"
    return query(expr, [{"p": items}])


def read(raw):
    before = deepcopy(raw)
    data = trial.review(raw, detailed=True)
    assert data["state"] == "ready" and raw == before
    rendered = eg.markdown(data) + json.dumps(data, ensure_ascii=False)
    for word in ("TCP", "UDP", "8080", "private-value", "jq_expr", ".items", "tool_call_id"):
        assert word not in rendered
    return data["groups"]


def test_number_no_longer_counts_as_protocol_even_with_one_shared_page():
    raw = _raw(
        [query(need("{protocol}"), err=ITERATE), query(need("{port}"), err=ITERATE)], [page(".port", [8080])]
    )
    (broad,) = trial.review(raw)["groups"]
    assert broad["coverage"] == "single_page" and broad["first_full"] == [3]
    transport, number = read(raw)
    assert transport["targets"] == ["protocol"] and transport["coverage"] == "none"
    assert number["targets"] == ["port_number"] and number["first_full"] == [3]


@pytest.mark.parametrize("value", ["TCP", "UDP", "SCTP", None, "", "tcp", 1, True, "TCP "])
@pytest.mark.parametrize("bound", [False, True])
def test_verified_protocol_can_be_shown_without_number(value, bound):
    failure, expr = _proposal(need("{a:.protocol}"))
    reply = _response(expr, [_ports([{"a": value}])]) if bound else page("{a:.protocol}", [{"a": value}])
    (group,) = read(_raw([failure], [reply]))
    assert group["first_full"] == ([2] if value in ("TCP", "UDP", "SCTP") else [])


@pytest.mark.parametrize(
    "field,key", [("protocol", "protocol"), ("name", "port_name"), ("appProtocol", "app_protocol")]
)
def test_missing_attributes_not_completed_from_another_snapshot(field, key):
    error = query(need("{port," + field + "}"), err=ITERATE)
    related = [
        page(".port", [8080]),
        page("{p:." + field + "}", [{"p": "TCP" if field == "protocol" else "private-value"}]),
    ]
    (group,) = read(_raw([error], related))
    assert group["coverage"] == "partial" and group["first_full"] == []
    assert [p["missing"] for p in group["pages"]] == [[key], ["port_number"]]


def test_aliases_checked_by_path_and_all_objects_must_contain_the_requested_values():
    error = query(need("{name,protocol,port}"), err=ITERATE)
    expr = "{protocol:.name,port:.protocol,name:.port}"
    first = {"protocol": "private-value", "port": "TCP", "name": 8080}
    second = {"protocol": None, "port": "UDP", "name": 8080}
    (group,) = read(_raw([error], [page(expr, [first, second])], [page(expr, [first])]))
    assert group["first_full"] == [3] and group["pages"][0]["missing"] == ["port_name"]


def test_raw_port_record_requires_whole_objects_and_unsupported_strings_stay_unknown():
    expr = IP.replace("{ready:", "{listener:.ports,ready:")
    reduced = page("{port,protocol}", [{"port": 8080, "protocol": "TCP"}])
    whole = query(".items[]|{p:.ports}", [{"p": [{"port": 8080}]}])
    (group,) = read(_raw([query(expr, err=BAD_IP)], [reduced], [whole]))
    assert group["targets"] == ["addresses", "port_record"]
    assert [p["call"] for p in group["pages"]] == [3]
    formatted = page(r'"\(.port)"', ["8080"])
    error = query(need(".port"), err=ITERATE)
    (numeric,) = read(_raw([error], [formatted]))
    assert numeric["coverage"] == "none"


@pytest.mark.parametrize(
    "values",
    [
        [{"p": "TCP", "q": "UDP"}],
        [{"p": "TCP", "q": None}],
        [{"p": "TCP"}],
        [],
        None,
        [{"p": "TCP", "q": "TCP", "extra": 1}],
    ],
)
def test_bad_duplicate_or_partial_protocol_output_never_counts(values):
    (group,) = read(_raw([query(need("{protocol}"), err=ITERATE)], [page("{p:.protocol,q:.protocol}", values)]))
    assert not group["pages"]


def test_bad_nested_copies_are_not_considered_even_when_one_member_matches():
    error, expr = _proposal(need("{a:.protocol}"))
    reply = _response(expr, [_ports([{"a": "TCP"}], [{"a": "UDP"}])])
    (group,) = read(_raw([error], [reply]))
    assert group["coverage"] == "none"


@pytest.mark.parametrize("port", [None, 0, True, "8080", 65536])
def test_nullable_number_distinct_from_malformed_number(port):
    failure = query(need("{port,protocol}"), err=ITERATE)
    reply = page("{n:.port,p:.protocol}", [{"p": "TCP", "n": port}])
    (group,) = read(_raw([failure], [reply]))
    assert group["coverage"] == ("partial" if port is None else "none")
    if port is None:
        assert group["pages"][0]["fields"] == ["protocol"]
        assert group["pages"][0]["missing"] == ["port_number"]


@pytest.mark.parametrize("damage", ["none", "extra", "duplicate", "different", "missing"])
def test_exact_binding_can_project_protocol_and_number_from_same_slice_only(damage):
    expr = need("{protocol}").replace("{e:", "{z:[.ports[]?|.port],e:")
    failed, edit = _proposal(expr)
    row = {"z": [8080], **_ports([{"protocol": "TCP"}], [{"protocol": "TCP"}])}
    if damage == "extra":
        row["z"].append(8081)
    if damage == "duplicate":
        row["e"][0]["p"].append({"protocol": "TCP"})
    if damage == "different":
        row["e"][1]["p"][0]["protocol"] = "UDP"
    if damage == "missing":
        row["e"].clear()
    (group,) = read(_raw([failed], [_response(edit, [row])]))
    assert group["targets"] == ["port_number", "protocol"]
    assert group["coverage"] == ("single_page" if damage == "none" else "none")


@pytest.mark.parametrize("source", ["name", "protocol", "appProtocol"])
@pytest.mark.parametrize("alias", ["name", "protocol", "appProtocol"])
@pytest.mark.parametrize("number", [True, False])
@pytest.mark.parametrize("value", [None, "", "TCP", "UDP", "SCTP", "TLS", True, 1])
def test_transport_lookup_never_uses_output_alias_as_field_path(source, alias, number, value):
    error = query(need("{protocol}"), err=ITERATE)
    columns = alias + ":." + source
    record = {alias: value}
    if number:
        columns += ",n:.port"
        record["n"] = 8080
    reply = page("{" + columns + "}", [record])
    (group,) = read(_raw([error], [reply]))
    assert bool(group["first_full"]) == (source == "protocol" and value in ("TCP", "UDP", "SCTP"))
