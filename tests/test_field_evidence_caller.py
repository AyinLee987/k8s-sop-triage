"""A port witness must be on the selectively edited slice, before any diagnosis."""

import json
from copy import deepcopy

import pytest
from test_cart_slice_fields import _PATHS, QUOTE, _packet
from test_decision_correction import _walk
from test_endpoint_dispatch import CORRECT, SECOND, _bad
from test_endpoint_overlap_review import _exchange
from test_endpoint_query import query
from test_tool_localization_query import _raw

from triage import field_evidence as evidence


def _evaluate(params, data):
    assistant, reply, _ = _exchange(params, data, "private")
    (request,) = assistant["tool_calls"]
    original = deepcopy((request, reply))
    result = evidence.caller_ports(request, reply)
    assert (request, reply) == original
    assert all(k not in repr(result) for k in ("private", "service", "slicePorts", "grpc", "TCP", "192.0.2"))
    return result


@pytest.mark.parametrize("reason,name", _PATHS)
@pytest.mark.parametrize("mode", ["aligned", "unknown_ready", "slice_port"])
@pytest.mark.parametrize("wrapped", [True, False])
def test_caller_subset_only_regardless_of_readiness_or_alignment(reason, name, mode, wrapped):
    params, data, rows = _packet(reason, name, mode, wrapped)
    assert _evaluate(params, data) == {"scope": "caller_slices", "state": "complete", "rows": 1, "populated": 1}
    rows.reverse()
    rows[0], rows[1] = rows[1], rows[0]
    assert _evaluate(params, data)["state"] == "complete"


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize(
    "item,state",
    [
        (None, "missing"),
        ([], "missing"),
        ([{"name": None, "port": 80, "protocol": "TCP"}], "missing"),
        ([{"name": "", "port": 80, "protocol": "TCP"}], "missing"),
        ([{"name": "x", "port": None, "protocol": "TCP"}], "missing"),
        ([{"name": "x", "port": 80, "protocol": None}], "missing"),
        ([{"name": "x", "port": 65535, "protocol": "UDP"}], "complete"),
        ([{"name": "x", "port": 1, "protocol": "SCTP"}], "complete"),
        (
            [{"name": "x", "port": 1, "protocol": "TCP"}, {"name": "y", "port": 80, "protocol": "TCP"}],
            "complete",
        ),
        ({}, "unverified"),
        ([True], "unverified"),
        ([{"port": 0}], "unverified"),
        ([{"name": "x", "port": 80, "protocol": "TCP"}] * 2, "unverified"),
        ([{"name": "x", "port": -1, "protocol": "UDP"}], "unverified"),
        ([{"name": "x", "port": True, "protocol": "TCP"}], "unverified"),
        ([{"name": "x", "port": 65536, "protocol": "UDP"}], "unverified"),
        ([{"name": "x", "port": 80, "protocol": "HTTP"}], "unverified"),
        ([{"name": "INVALID", "port": 80, "protocol": "TCP"}], "unverified"),
    ],
)
def test_missing_and_malformed_fields_are_distinct(wrapped, item, state):
    params, data, rows = _packet(QUOTE, "shippingservice", "aligned", wrapped)
    rows[1]["slicePorts"] = item
    assert _evaluate(params, data)["state"] == state


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize(
    "case", ["peer", "target", "members", "extra", "count", "service", "unexpected", "api", "duplicate"]
)
def test_provenance_vetoes(wrapped, case):
    params, data, rows = _packet(QUOTE, "shippingservice", "aligned", wrapped)
    if case == "peer":
        rows[0]["slicePorts"] = rows[1]["slicePorts"]
    if case == "target":
        del rows[1]["slicePorts"]
    if case == "members":
        rows[1]["members"] = [None]
    if case == "extra":
        rows[1]["members"][0]["extra"] = 0
    if case == "count":
        data["total_items_processed"] += 1
    if case == "service":
        rows[1]["svc"] = rows[0]["svc"]
    if case == "unexpected":
        params["jq_expr"] = params["jq_expr"].replace("else {}", "else {slicePorts:null}")
    if case == "api":
        data["scope"]["api_version"] = "v1"
    if case == "duplicate":
        rows[1]["sliceName"] = rows[0]["sliceName"]
    assert _evaluate(params, data) == {"state": "unverified"}


@pytest.mark.parametrize("wrapped", [True, False])
def test_distinguish_partial_caller_observation_and_no_target(wrapped):
    params, data, rows = _packet(QUOTE, "shippingservice", "aligned", wrapped)
    rows[2].update(svc=rows[1]["svc"], slicePorts=None)
    assert _evaluate(params, data) == {"scope": "caller_slices", "state": "partial", "rows": 2, "populated": 1}
    for row in rows[1:]:
        row["svc"] = rows[0]["svc"]
        del row["slicePorts"]
    assert _evaluate(params, data) == {"scope": "caller_slices", "state": "absent", "rows": 0, "populated": 0}


@pytest.mark.parametrize("ips,state", [([], "missing"), (["192.0.2.8"], "complete"), (["bad"], "unverified")])
def test_same_nonempty_transport_with_three_different_meanings(ips, state):
    before = _raw([_bad()], [query(SECOND)])["messages"]
    call = query(CORRECT, [{"peers": ips}])
    result = call["result"]
    result["data"] = json.dumps({**json.loads(result["data"]), "total_items_processed": 1})
    after = _raw([_bad()], [call])["messages"]
    actor, steps = _walk([*before[:-2], *after[-2:]], "fields")
    assert steps == [False, True, False] and actor.adopted["receipt"] == "nonempty"
    assert actor.evidence["state"] == state
    assert "192.0.2" not in repr(vars(actor))
