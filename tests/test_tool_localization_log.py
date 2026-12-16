"""First supported diagnostic across log and Kubernetes requests, independent of any grade."""

import json
from copy import deepcopy

import pytest
from test_log_arguments import ERR, SECRET, broken, trace
from test_tool_localization_query import _raw, _table

from triage import log_arguments, tool_localization


def _check(record):
    saved = deepcopy(record)
    located = tool_localization.locate(record)
    assert record == saved
    serialized = json.dumps(located, ensure_ascii=False)
    for private in (
        SECRET,
        "private-token",
        "namespace",
        "filter",
        "http.",
        "fetch_pod_logs",
        ERR,
        "tool_call_id",
    ):
        assert private not in serialized
    return located


@pytest.mark.parametrize("pair", [False, True])
@pytest.mark.parametrize("defect", ["unquoted", "missing_value"])
@pytest.mark.parametrize("history", ["messages", "conversation_history", "both"])
def test_log_grammar_and_error_pair_survives_aliases_or_an_independent_control(defect, history, pair):
    args = broken() if defect == "unquoted" else broken(replacement="")
    record = trace(args, later=None if pair else [])
    if history != "messages":
        record["conversation_history"] = deepcopy(record["messages"])
        if history == "conversation_history":
            del record["messages"]
    view = _check(record)
    assert view["state"] == "ready"
    assert (
        view["hits"]
        == view["first"]
        == view["first_visible"]
        == [{"call": 1, "turn": 1, "visible_from": 2, "basis": "invalid_json", "code": "log_" + defect}]
    )


@pytest.mark.parametrize("hint", [False, True])
def test_verified_log_annotation_retains_the_same_failure(hint):
    record = trace(later=[])
    if hint:
        record["log_feedback_mode"] = log_arguments.HINT_MODE
        record["messages"][1]["content"] += log_arguments.hint(log_arguments.diagnose(broken()))
    assert _check(record)["first"][0]["code"] == "log_unquoted"


@pytest.mark.parametrize("location", ["result", "call", "reply"])
@pytest.mark.parametrize(
    "patch",
    [
        {"data": "private-token"},
        {"images": ["private-token"]},
        {"error": "other"},
        {"status": "success"},
        {"return_code": True},
        {"return_code": 1},
    ],
)
def test_inconsistent_error_metadata_never_authorizes_a_log_failure(location, patch):
    record = trace(later=[])
    call = record["tool_calls"][0]
    {"reply": record["messages"][1], "call": call, "result": call["result"]}[location].update(patch)
    assert not _check(record)["hits"]


@pytest.mark.parametrize(
    "patch",
    [
        {"name": "fetch_skill"},
        {"name": ""},
        {"content": ERR + ":\n\n"},
        {"content": "private-token " + ERR},
        {"content": None},
    ],
)
def test_bare_missing_namespace_or_wrong_tool_does_not_establish_a_parse_error(patch):
    record = trace(later=[])
    record["messages"][1].update(patch)
    assert not _check(record)["hits"]


def _combined(*, parallel=False, delayed=False):
    record = trace(later=[])
    table = _raw([_table()])
    log_req, log_reply, final = record["messages"]
    table_req, table_reply = table["messages"][2:4]
    if parallel:
        table_req["tool_calls"].extend(log_req["tool_calls"])
        record["messages"] = [table_req, log_reply, table_reply, final]
    elif delayed:
        record["messages"] = [
            table_req,
            log_req,
            log_reply,
            {"role": "assistant", "content": "private-token"},
            table_reply,
            final,
        ]
    else:
        record["messages"] = [table_req, table_reply, log_req, log_reply, final]
    record["tool_calls"].extend(table["tool_calls"])
    return record


@pytest.mark.parametrize("parallel,delayed", [(True, False), (False, False), (False, True)])
def test_distinguish_storage_order_request_order_and_first_visible_evidence(parallel, delayed):
    record = _combined(parallel=parallel, delayed=delayed)
    result = _check(record)
    assert result["state"] == "ready" and len(result["hits"]) == 2
    first = {row["code"] for row in result["first"]}
    visible = {row["code"] for row in result["first_visible"]}
    assert first == ({"columns", "log_unquoted"} if parallel else {"columns"})
    assert visible == ({"log_unquoted"} if delayed else first)
    if delayed:
        assert result["first"][0]["call"] == 2 and result["first"][0]["visible_from"] == 4
        assert result["first_visible"][0]["call"] == 1 and result["first_visible"][0]["visible_from"] == 3


@pytest.mark.parametrize(
    "patch",
    [
        {"num_compactions": 1},
        {"num_compactions": False},
        {"num_llm_calls": 1},
        {"num_llm_calls": 3.0},
        {"num_llm_calls": True},
        {"error": "private-token"},
        {"record_only": True},
        {"conversation_history": []},
        {"result": "inconsistent"},
        {"cart_feedback_mode": "private-token"},
    ],
)
def test_partial_trace_must_not_fall_back_to_the_other_tool_family(patch):
    record = {**_combined(), **patch}
    assert _check(record) == {"state": "abstain", "hits": [], "first": [], "first_visible": [], "withheld": {}}


@pytest.mark.parametrize("record", [None, [], "private-token", 42, {}, {"messages": [True]}])
def test_unsupported_shapes_are_not_silent_negatives(record):
    assert tool_localization.locate(record)["state"] == "abstain"
