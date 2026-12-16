"""Check evidence within one synthetic EndpointSlice reply before crediting a later retry."""

import json

import pytest
from test_endpoint_query import query
from test_endpoint_retry_visibility import _messages

from triage import endpoint_retry

NESTED = ".items[]|{n:(.endpoints|length),e:[.endpoints[]?|{a:.addresses,p:.ports}],top:.ports}"
FLAT = ".items[]|{n:(.endpoints|length),ready:[.endpoints[]?.addresses[]?],top:.ports}"
ALIASES = ".items[]|{p:[.ports[]?|{n:.port,f:.port}]}"
ADDRESSES = ["192.0.2.1", "192.0.2.2"]
PORTS = [{"port": 443}]


def _observe(expr, rows):
    messages, indices = _messages([query(expr, rows)], [query(expr)])
    # Stop before the retry returns. Its warning can only come from the first reply.
    replay = endpoint_retry.scan(messages[:-2], indices)
    (observation,) = replay["observations"]
    return observation, replay["decisions"][1]


def _nested(count, *addresses):
    return {"n": count, "e": [{"a": a, "p": None} for a in addresses], "top": PORTS}


@pytest.mark.parametrize(
    "rows",
    [
        [_nested(0, ADDRESSES)],
        [_nested(2, ADDRESSES)],  # Two addresses still belong to a single endpoint.
        [_nested(1, ADDRESSES), _nested(1)],
        [_nested(0, ADDRESSES), _nested(1)],  # Equal totals across slices hide both conflicts.
    ],
)
def test_inconsistent_endpoint_count_cannot_supply_evidence_or_a_prior_error(rows):
    observed, retry = _observe(NESTED, rows)
    assert not {"issue", "addresses", "slices_with_ports"}.intersection(observed)
    assert not retry["previous_errors"] and not retry["repeated"]


def test_only_the_consistent_reply_can_support_a_later_retry():
    messages, indices = _messages(
        [query(NESTED, [_nested(0, ADDRESSES)])],
        [query(NESTED, [_nested(1, ADDRESSES)])],
        [query(NESTED)],
    )
    _, second, third = endpoint_retry.scan(messages[:-2], indices)["decisions"]
    assert not second["repeated"]
    assert third["repeated"] == ["port_missing"] and third["previous_errors"] == [2]


@pytest.mark.parametrize("serialized", [False, True])
def test_one_multihomed_endpoint_and_an_empty_slice_support_the_same_port_finding(serialized):
    expr = NESTED
    rows = [_nested(1, ADDRESSES), _nested(0)]
    if serialized:
        expr = expr.replace("|length", "|tostring|length")
        rows[0]["n"] = len(json.dumps([{"addresses": ADDRESSES}], separators=(",", ":")))
        rows[1]["n"] = len("[]")
    observed, retry = _observe("[" + expr + "]", [rows])
    assert observed["issue"] == "port_missing"
    assert observed["addresses"] == 2 and observed["slices_with_ports"] == 2
    assert observed.get("serialized_lengths") == (2 if serialized else None)
    assert retry["previous_errors"] == [1] and retry["repeated"] == ["port_missing"]


@pytest.mark.parametrize("count", [0, 1, 2])
def test_flattened_addresses_do_not_count_endpoints_but_require_at_least_one(count):
    observed, _ = _observe(FLAT, [{"n": count, "ready": ADDRESSES, "top": PORTS}])
    if count == 0:
        assert not {"issue", "addresses", "slices_with_ports"}.intersection(observed)
    else:
        assert observed["issue"] == "ready_label"
        assert observed["addresses"] == 2 and observed["slices_with_ports"] == 1


@pytest.mark.parametrize(
    "port",
    [
        {"n": 80, "f": 443},
        {"n": 80},
        {"f": 80},
        {"n": 80, "f": 80, "extra": 80},
        {"n": 1, "f": True},
        {"n": 80, "f": 80.0},
        {"n": 80, "f": "80"},
        {"n": "80", "f": "80"},
    ],
)
def test_every_projected_port_must_have_exact_and_consistent_integer_aliases(port):
    observed, _ = _observe(ALIASES, [{"p": [{"n": 443, "f": 443}, port]}])
    assert "slices_with_ports" not in observed


@pytest.mark.parametrize(
    "expr,ports",
    [
        (ALIASES, [{"f": 1, "n": 1}, {"n": 65535, "f": 65535}]),
        (".items[]|{p:[.ports[]|{port,f:.port,name}]}", [{"name": "web", "port": 80, "f": 80}]),
        (".items[]|{p:[.ports[]?|.port]}", [80, 443]),
        (".items[]|{p:.ports}", [{"port": 80, "protocol": "TCP"}]),
    ],
)
def test_aliases_are_compared_per_port_and_only_for_object_projections(expr, ports):
    observed, _ = _observe(expr, [{"p": ports}])
    assert observed["slices_with_ports"] == 1
