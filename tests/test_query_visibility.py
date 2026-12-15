"""Synthetic Kubernetes replies. Only evidence visible in the linked turn can identify an empty query."""

import json
from copy import deepcopy

import pytest

from triage import query_review, trajectory

PRIVATE = "NEVER_EXPORT_QUERY_DETAIL"
TOOLS = {"table": "kubernetes_tabular_query", "jq": "kubernetes_jq_query"}
ERRORS = {
    "table": "error: invalid array index 9",
    "jq": 'jq expression failed: jq: error (at <stdin>:1): Cannot index string with string "id"',
}
CATEGORIES = {"table": "columns", "jq": "jq_index"}


@pytest.fixture(params=["table", "jq"])
def kind(request):
    return request.param


def _query(kind, stderr=None):
    scope = {"namespace": "boutique", "field_selector": None, "label_selector": None}
    params = {"kind": "pods", **scope}
    payload = {"scope": scope, "stderr": stderr, "notes": []}
    if kind == "table":
        params.update(columns="N:.metadata.name", filter_pattern=None)
        payload.update(count=0, header="N", rows=[])
    else:
        params.update(jq_expr=".metadata.name")
        scope.update(resource="pods", api_version="v1")
        payload.update(total_items_processed=1, matches_found=0, results=[])
    return params, json.dumps(payload)


def _record(kind, stderr=None, header="bare"):
    """Bracket the tested call with two independently verifiable successes."""
    messages, calls = [], []
    for i, tool in enumerate(("table", kind, "jq"), 1):
        name, cid = TOOLS[tool], f"{PRIVATE}-{i}"
        params, body = _query(tool, stderr if i == 2 else None)
        request = {"id": cid, "function": {"name": name, "arguments": json.dumps(params)}}
        meta = {"tool_name": name, "tool_call_id": cid}
        calls.append({**meta, "result": {"status": "success", "data": body, "params": params}})
        if i == 2 and header != "bare":
            body = "tool_call_metadata=" + json.dumps(meta) + "\n" + body
            if header == "full":
                body = (
                    f"Params used for the tool call: {json.dumps(params)}. "
                    f"The tool call output follows on the next line.\n{body}"
                )
        messages.append({"role": "assistant", "tool_calls": [request]})
        messages.append({"role": "tool", "name": name, "tool_call_id": cid, "content": body})
    answer = json.dumps({"root_causes": []})
    messages.append({"role": "assistant", "content": answer})
    return {"result": answer, "messages": messages, "tool_calls": calls}


def _assess(raw, kind):
    trace = trajectory.review(raw)
    before = deepcopy((raw, trace))
    rows = query_review.assess(raw, trace)
    assert (raw, trace) == before
    exported = json.dumps(rows, ensure_ascii=False)
    for text in (PRIVATE, "Cannot index string", "invalid array index", ".metadata.name", "tool_call_metadata"):
        assert text not in exported
    assert len(rows) == 3
    indexed = {item["call"]: item for item in rows}
    assert indexed[1]["category"] == indexed[3]["category"] == "empty"
    item = indexed[2]
    assert (item["turn"], item["visible_from"], item["kind"]) == (2, 3, kind)
    return item


@pytest.mark.parametrize("header", ["bare", "metadata", "full"])
@pytest.mark.parametrize("failed", [False, True])
def test_visible_empty_and_explicit_failure_have_different_meanings(kind, header, failed):
    raw = _record(kind, ERRORS[kind] if failed else None, header)
    item = _assess(raw, kind)
    assert item["args_valid"] is True
    assert item["category"] == (CATEGORIES[kind] if failed else "empty")


def test_unrecognized_stderr_cannot_establish_an_empty_query_or_a_specific_error(kind):
    raw = _record(kind, f"Warning: {PRIVATE}")
    assert _assess(raw, kind)["category"] in ("other_stderr", "unknown")


@pytest.mark.parametrize("defect", ["archive_only", "visible_only", "partial", "inner_id", "saved_params", "echo"])
def test_unverified_body_cannot_be_used_for_either_conclusion(kind, defect):
    raw = _record(kind, header="full" if defect == "echo" else "metadata")
    result = raw["tool_calls"][1]["result"]
    reply = raw["messages"][3]
    _, failure = _query(kind, ERRORS[kind])
    if defect == "archive_only":
        result["data"] = failure
    elif defect == "visible_only":
        reply["content"] = reply["content"].replace(result["data"], failure)
    elif defect == "partial":
        reply["content"] = reply["content"][:-7]
    elif defect == "inner_id":
        reply["content"] = reply["content"].replace(f"{PRIVATE}-2", f"{PRIVATE}-3")
    elif defect == "echo":
        reply["content"] = reply["content"].replace("boutique", PRIVATE, 1)
    else:
        result["params"]["namespace"] = PRIVATE
    assert _assess(raw, kind)["category"] == "unknown"


@pytest.mark.parametrize("location", ["call", "result"])
@pytest.mark.parametrize("field,value", [("error", PRIVATE), ("return_code", 1), ("return_code", False)])
def test_nominal_success_with_conflicting_execution_status_is_untrusted(kind, location, field, value):
    raw = _record(kind, ERRORS[kind])
    call = raw["tool_calls"][1]
    source = call if location == "call" else call["result"]
    source[field] = value
    assert _assess(raw, kind)["category"] == "unknown"


@pytest.mark.parametrize("defect", ["duplicate", "negative", "boolean", "scope", "selector", "missing_list"])
def test_invalid_or_unrelated_table_cannot_prove_zero_matches(kind, defect):
    raw = _record(kind)
    result = raw["tool_calls"][1]["result"]
    payload = json.loads(result["data"])
    if defect == "duplicate":
        body = '{"stderr":' + json.dumps(ERRORS[kind]) + "," + result["data"][1:]
    else:
        if defect in ("negative", "boolean"):
            payload["count" if kind == "table" else "matches_found"] = -1 if defect == "negative" else False
        elif defect == "scope":
            payload["scope"]["namespace"] = PRIVATE
        elif defect == "selector":
            payload["scope"]["label_selector"] = PRIVATE
        else:
            del payload["rows" if kind == "table" else "results"]
        body = json.dumps(payload)
    result["data"] = raw["messages"][3]["content"] = body
    assert _assess(raw, kind)["category"] == "unknown"


@pytest.mark.parametrize("processed", [-1, False])
def test_jq_zero_matches_requires_a_valid_processed_count(processed):
    raw = _record("jq")
    result = raw["tool_calls"][1]["result"]
    payload = json.loads(result["data"])
    payload["total_items_processed"] = processed
    result["data"] = raw["messages"][3]["content"] = json.dumps(payload)
    assert _assess(raw, "jq")["category"] == "unknown"
