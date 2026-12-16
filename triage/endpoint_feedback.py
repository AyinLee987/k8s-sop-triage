"""One optional Holmes serialization hint per verified EndpointSlice reply. No retry or request edits."""

from __future__ import annotations

import json

from triage import endpoint_query, feedback_adapter, query_review, tool_evidence

MODE = "endpoint-slice-fields-v1"
TOOL = "kubernetes_jq_query"
KEY = "endpoint_query_hint"

# Keep the stored hint independent of identifiers, result strings, user labels and future attempts.
ADDRESS = "EndpointSlice addresses are strings. Read .addresses[] without .ip."
PORTS = "Read .ports on the containing EndpointSlice before iterating over .endpoints[]."
VISIBLE = "The containing slice already lists port numbers. Check its .ports before querying again."
READY = "The ready list contains unfiltered addresses. Check each endpoint's .conditions.ready."


def advice(params, saved):
    """Same function for result rendering and offline validation. Never trust incoming hints."""
    if (
        not query_review._valid_query("jq", params)
        or params["kind"].lower() != "endpointslices"
        or not isinstance(saved, str)
        or len(saved) > 131072
    ):
        return None
    data = query_review._object(saved)
    category = query_review._classify("jq", params, data)
    if (
        category not in ("nonempty", "jq_index", "jq_iterate")
        or data["scope"]["api_version"] != "discovery.k8s.io/v1"
    ):
        return None
    try:
        issue = endpoint_query._check(endpoint_query._projection(params["jq_expr"]), data, category)
    except ValueError:
        return None
    if not issue:
        return None
    if issue["issue"] == "address_index":
        return ADDRESS + (" " + PORTS if issue["also_reads_nested_ports"] else "")
    if issue["issue"] in ("port_iteration", "port_missing"):
        hint = VISIBLE if issue.get("slices_with_ports") else PORTS
        return hint + (" " + READY if issue.get("addresses_named_ready") else "")
    return READY if issue["issue"] == "ready_label" else None


def adapt(invoke, result_type):
    return feedback_adapter.adapt(
        invoke, result_type, tool=TOOL, key=KEY, advice=advice, marker="_endpoint_feedback_mode", mode=MODE
    )


def install(dispatcher, result_type):
    feedback_adapter.install(dispatcher,result_type,adapt)


def sample():
    """Small synthetic query and response to check a local serializer without calling a tool."""
    scope = {"namespace": "example", "field_selector": None, "label_selector": None}
    params = {
        "kind": "endpointslices",
        **scope,
        "jq_expr": ".items[] | {addresses: [.endpoints[]?.addresses[]?.ip]}",
    }
    data = {
        "scope": {**scope, "resource": params["kind"], "api_version": "discovery.k8s.io/v1"},
        "notes": [],
        "matches_found": 0,
        "total_items_processed": 0,
        "results": [],
        "stderr": 'jq expression failed: jq: error (at <stdin>:1): Cannot index string with string "ip"',
    }
    return params, data


def check_loaded(result_type, structured_type):
    from types import SimpleNamespace

    params, data = sample()
    request = SimpleNamespace(
        id="local-test", function=SimpleNamespace(name=TOOL, arguments=json.dumps(params))
    )
    result = structured_type(status="success", params=params, data=data, return_code=0)
    call = result_type(tool_name=TOOL, tool_call_id=request.id, result=result, description="")
    original = call.to_llm_message()
    client = call.to_client_dict()
    tagged = adapt(lambda *_: call, result_type)(None, request, [])
    message = tagged.to_llm_message()
    problem, visible = tool_evidence.unpack(message["content"], params, request.id, TOOL, endpoint_hint=ADDRESS)
    if (
        problem
        or visible != client["result"]["data"]
        or tagged.to_client_dict() != client
        or tagged.to_llm_message(extra_metadata={"reserved": True}) != call.to_llm_message({"reserved": True})
        or message != call.to_llm_message(extra_metadata={KEY: ADDRESS})
        or original == message
        or call.to_llm_message() != original
    ):
        raise ValueError("unexpected EndpointSlice message format")
