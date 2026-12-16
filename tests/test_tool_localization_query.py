"""Synthetic Kubernetes call diagnostics, kept separate from report grading and failure attribution."""

import json
from copy import deepcopy

import pytest
from test_endpoint_feedback import CASES, archived
from test_endpoint_query import ARRAY, BAD_IP, IP, REQUIRED, query
from test_query_comparison import COMPILE, DENIED, ITERATE, SELECTOR, entry, history
from test_query_visibility import ERRORS, PRIVATE
from test_trajectory_cost import SECRET

from triage import endpoint_feedback, tool_evidence

_BAD_EXPR = ".items[] | {name: .metadata.name"
_INDEX = ".spec.containers[9].name"


def _table(expr=_INDEX, error=ERRORS["table"], **selectors):
    return entry("table", expr=expr, error=error, change=selectors, scope=selectors)


def _raw(*turns):
    """Render complete argument echoes and identity headers for every synthetic request."""
    raw = history(*deepcopy(turns))
    raw["prompt_version"] = "v4"
    calls = {call["tool_call_id"]: call for call in raw["tool_calls"]}
    for msg in raw["messages"]:
        if msg["role"] != "tool":
            continue
        saved = calls[msg["tool_call_id"]]
        header = {k: saved[k] for k in ("tool_name", "tool_call_id")}
        echo = tool_evidence._ECHO + json.dumps(saved["result"]["params"]) + tool_evidence._END
        msg["content"] = echo + tool_evidence._META + json.dumps(header) + saved["result"]["data"]
    return raw


def _locate(raw):
    from triage.tool_localization import locate

    original = deepcopy(raw)
    found = locate(raw)
    assert raw == original
    assert found["state"] in {"ready", "abstain"}
    text = json.dumps(found, allow_nan=False)
    for token in (
        PRIVATE,
        SECRET,
        _INDEX,
        ".metadata.name",
        ".endpoints[]",
        "Cannot index string",
        "Cannot iterate over null",
        "invalid array index",
        "unexpected token",
        "invalid selector",
        "private-filter",
        "tool_call_metadata=",
        "synthetic-image",
        endpoint_feedback.ADDRESS,
    ):
        assert token not in text
    return found


def _assert_hits(raw, expected):
    found = _locate(raw)
    assert found["state"] == "ready"
    hits = found["hits"]
    assert len(hits) == len(expected)
    assert {(row["turn"], row["visible_from"], row["call"], row["code"]) for row in hits} == set(expected)
    for key, field in [("first", "turn"), ("first_visible", "visible_from")]:
        earliest = min(row[field] for row in hits)
        tied = [row for row in hits if row[field] == earliest]
        assert sorted(found[key], key=lambda r: r["call"]) == sorted(tied, key=lambda r: r["call"])
    return found


def _no_hit(raw):
    found = _locate(raw)
    assert not found["hits"] and not found["first"] and not found["first_visible"]


@pytest.mark.parametrize(
    "item,code",
    [
        (query(IP, err=BAD_IP), "jq_index"),
        (query(REQUIRED, err=ITERATE), "jq_iterate"),
        (entry(expr=_BAD_EXPR, error=COMPILE), "jq_syntax"),
        (_table(), "columns"),
        (_table(error="error: array index out of bounds: index 9"), "columns"),
        (_table(".metadata.name", SELECTOR, label_selector="private-filter in ("), "selector"),
        (_table(".metadata.name", SELECTOR, field_selector="private-filter=="), "selector"),
    ],
)
def test_only_one_bound_diagnostic_is_needed_without_a_later_control(item, code):
    _assert_hits(_raw([item]), [(1, 2, 1, code)])


@pytest.mark.parametrize("case,code", [(0, "jq_index"), (1, "jq_iterate")])
def test_verified_endpoint_annotation_does_not_change_the_original_coordinates(case, code):
    raw = archived(CASES[case][0])
    raw["prompt_version"] = "v4"
    assert tool_evidence.metadata_field(raw["messages"][3]["content"], endpoint_feedback.KEY)
    _assert_hits(raw, [(1, 2, 1, code)])


@pytest.mark.parametrize("damage", ["wrong_hint", "wrong_mode", "unmarked"])
def test_unbound_advice_cannot_authorize_a_runtime_diagnostic(damage):
    raw = archived(CASES[0][0])
    raw["prompt_version"] = "v4"
    if damage == "wrong_hint":
        reply = raw["messages"][3]
        reply["content"] = reply["content"].replace(endpoint_feedback.ADDRESS, endpoint_feedback.PORTS)
    elif damage == "wrong_mode":
        raw["endpoint_feedback_mode"] = "foreign"
    else:
        del raw["endpoint_feedback_mode"]
    _no_hit(raw)


@pytest.mark.parametrize(
    "item",
    [
        _table(".metadata.name"),
        _table(".spec.containers[].name"),
        _table(".metadata.name", SELECTOR),
        _table(".metadata.name", SELECTOR, label_selector=""),
        _table(".metadata.name", SELECTOR, field_selector="   "),
        entry(expr=".", error=COMPILE),
        entry(expr=".metadata.name", error=COMPILE),
        entry(expr=_BAD_EXPR, error=COMPILE.splitlines()[0]),
        entry(expr=_BAD_EXPR, error=DENIED),
        entry(expr=_BAD_EXPR, error=COMPILE, rows=1),
        entry(expr=_BAD_EXPR, error=COMPILE, notes=["partial"]),
        entry(expr=IP, error=BAD_IP),
        query(REQUIRED, err=BAD_IP),
        query(IP, err=ITERATE),
        query(IP, err=ERRORS["jq"]),
        query(ARRAY, err=ITERATE),
        query(IP, err=BAD_IP, version="v1"),
        query(IP),
        CASES[2][0],
        CASES[5][0],
    ],
)
def test_stderr_without_matching_operation_or_verified_endpoint_projection_is_not_a_hit(item):
    _no_hit(_raw([item]))


@pytest.mark.parametrize(
    "damage",
    [
        "bare",
        "metadata_only",
        "wrong_echo",
        "no_name",
        "tool_name",
        "header_tool",
        "header_id",
        "extra_header",
        "duplicate_header",
        "saved_params",
        "saved_body",
        "whitespace",
        "clipped",
        "image",
    ],
)
def test_legacy_or_inconsistent_replies_do_not_establish_a_confirmed_step(damage):
    raw = _raw([_table()])
    reply = raw["messages"][3]
    saved = raw["tool_calls"][0]["result"]
    text = reply["content"]
    if damage == "bare":
        reply["content"] = saved["data"]
    elif damage == "metadata_only":
        reply["content"] = text.split("\n", 1)[1]
    elif damage == "wrong_echo":
        reply["content"] = text.replace(_INDEX, ".metadata.name", 1)
    elif damage == "no_name":
        del reply["name"]
    elif damage == "tool_name":
        reply["name"] = "kubernetes_jq_query"
    elif damage == "header_tool":
        reply["content"] = text.replace("kubernetes_tabular_query", "kubernetes_jq_query", 1)
    elif damage == "header_id":
        reply["content"] = text.replace(reply["tool_call_id"], "other", 1)
    elif damage == "extra_header":
        reply["content"] = text.replace('{"tool_name":', '{"extra":true,"tool_name":', 1)
    elif damage == "duplicate_header":
        reply["content"] = text.replace('{"tool_name":', '{"tool_name":"other","tool_name":', 1)
    elif damage == "saved_params":
        saved["params"]["columns"] = "N:.metadata.name"
    elif damage == "saved_body":
        saved["data"] = saved["data"].replace("index 9", "index 8")
    elif damage == "whitespace":
        reply["content"] += " "
    elif damage == "clipped":
        reply["content"] = text[:-1]
    else:
        saved["images"] = ["synthetic-image"]
    _no_hit(raw)


@pytest.mark.parametrize("level", ["call", "result", "message"])
@pytest.mark.parametrize(
    "field,value", [("return_code", False), ("return_code", 1), ("status", "no_data"), ("error", "other")]
)
def test_an_outer_failure_or_conflicting_status_blocks_confirmation(level, field, value):
    raw = _raw([entry(expr=_BAD_EXPR, error=COMPILE)])
    call = raw["tool_calls"][0]
    target = {"call": call, "result": call["result"], "message": raw["messages"][3]}[level]
    target[field] = value
    _no_hit(raw)


@pytest.mark.parametrize("where", ["visible", "saved"])
def test_only_crlf_normalization_is_allowed_between_visible_and_saved_json(where):
    item = _table()
    item["result"]["data"] = json.dumps(json.loads(item["result"]["data"]), indent=2)
    raw = _raw([item])
    if where == "visible":
        reply = raw["messages"][3]
        reply["content"] = reply["content"].replace("\n", "\r\n")
    else:
        result = raw["tool_calls"][0]["result"]
        result["data"] = result["data"].replace("\n", "\r\n")
    _assert_hits(raw, [(1, 2, 1, "columns")])


def test_simultaneous_requests_are_tied_even_if_archive_and_reply_orders_differ():
    raw = _raw([_table(), query(IP, err=BAD_IP)], [entry(expr=_BAD_EXPR, error=COMPILE)])
    raw["tool_calls"].reverse()
    _assert_hits(raw, [(1, 2, 3, "columns"), (1, 2, 2, "jq_index"), (2, 3, 1, "jq_syntax")])


def test_first_requested_and_first_visible_have_different_ties_for_delayed_returns():
    selector = _table(".metadata.name", SELECTOR, label_selector="private-filter in (")
    raw = _raw([entry(expr=_BAD_EXPR, error=COMPILE), _table()], [selector])
    system, user, first, columns, syntax, second, invalid, final = raw["messages"]
    pause = {"role": "assistant", "content": PRIVATE, "token_count": 1}
    raw.update(messages=[system, user, first, second, invalid, columns, pause, syntax, final], num_llm_calls=4)
    found = _assert_hits(raw, [(1, 4, 1, "jq_syntax"), (1, 3, 2, "columns"), (2, 3, 3, "selector")])
    assert {row["call"] for row in found["first"]} == {1, 2}
    assert {row["call"] for row in found["first_visible"]} == {2, 3}


def test_query_warning_and_later_success_are_not_earlier_confirmed_errors():
    raw = _raw([entry(expr=".", error=COMPILE)], [_table()], [entry("table", expr=".metadata.name", rows=1)])
    _assert_hits(raw, [(2, 3, 2, "columns")])


@pytest.mark.parametrize("subscript", [" ", "\t", "   \t   "])
def test_whitespace_alone_is_not_a_table_subscript(subscript):
    _no_hit(_raw([_table(f".spec.containers[{subscript}].name")]))


@pytest.mark.parametrize("subscript", [" 9 ", "\t9\t"])
def test_padding_does_not_hide_an_actual_table_subscript(subscript):
    _assert_hits(_raw([_table(f".spec.containers[{subscript}].name")]), [(1, 2, 1, "columns")])


@pytest.mark.parametrize("where", ["call", "message"])
def test_unexpected_images_outside_the_structured_result_also_block_confirmation(where):
    raw = _raw([entry(expr=_BAD_EXPR, error=COMPILE)])
    target = raw["tool_calls"][0] if where == "call" else raw["messages"][3]
    target["images"] = ["synthetic-image"]
    _no_hit(raw)
