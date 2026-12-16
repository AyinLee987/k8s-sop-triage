"""Only synthetic transcripts. Compare the observable projection independently of any diagnosis."""

import json
from copy import deepcopy

import pytest
from test_log_arguments import ERR, FIXED, SECRET, trace
from test_query_comparison import COMPILE, DENIED, entry
from test_query_visibility import PRIVATE, TOOLS
from test_tool_localization_log import _combined
from test_tool_localization_query import _INDEX, _raw, _table
from test_trajectory_cost import SECRET as USER_TEXT

_TOKEN = "sensitive-value-for-blinding"
_LOG = "fetch_pod_logs"
_CORE = {"call", "turn", "visible_from", "tool", "status", "arguments"}


def _project(raw):
    from triage import blind_history

    original = deepcopy(raw)
    result = blind_history.project(raw)
    assert raw == original
    if result is None:
        return None
    assert set(result) == {"turns", "events"}
    assert type(result["turns"]) is int and isinstance(result["events"], list)
    for i, row in enumerate(result["events"], 1):
        assert set(row) in (_CORE, _CORE | {"count", "stderr"})
        assert all(type(row[k]) is int for k in ("call", "turn", "visible_from"))
        assert row["call"] == i and 1 <= row["turn"] < row["visible_from"] <= result["turns"]
        assert row["status"] in ("success", "no_data", "error", "unknown")
        assert row["arguments"] in ("object", "non_object", "unreadable")
        if "count" in row:
            assert row["tool"] in TOOLS.values()
            assert type(row["count"]) is int and row["count"] >= 0 and type(row["stderr"]) is bool
    encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
    for secret in (
        _TOKEN,
        PRIVATE,
        USER_TEXT,
        SECRET,
        ERR,
        _INDEX,
        FIXED["pod_name"],
        "private-token",
        "namespace",
        "tool_call_id",
        "invalid array index",
        "root_causes",
        "tool_call_metadata",
    ):
        assert secret not in encoded
    return result


def _event(tool, *, call=1, turn=1, visible=2, arguments="object", status="success", **facts):
    return {
        "call": call,
        "turn": turn,
        "visible_from": visible,
        "tool": tool,
        "arguments": arguments,
        "status": status,
        **facts,
    }


def _one(raw):
    view = _project(raw)
    assert view["turns"] == 2
    (event,) = view["events"]
    return event


@pytest.mark.parametrize("parallel", [False, True])
def test_delayed_and_parallel_responses_keep_archive_numbering_and_distinct_visibility(parallel):
    raw = _combined(parallel=parallel, delayed=not parallel)
    assert _project(raw) == {
        "turns": 2 if parallel else 4,
        "events": [
            _event(
                _LOG,
                turn=1 if parallel else 2,
                visible=2 if parallel else 3,
                arguments="unreadable",
                status="error",
            ),
            _event(TOOLS["table"], call=2, visible=2 if parallel else 4, count=0, stderr=True),
        ],
    }


def test_archive_order_is_independent_of_request_order_and_return_order():
    raw = _raw([_table(), entry(rows=2)], [entry("table", rows=3)])
    raw["tool_calls"].reverse()
    assert _project(raw) == {
        "turns": 3,
        "events": [
            _event(TOOLS["table"], turn=2, visible=3, count=3, stderr=False),
            _event(TOOLS["jq"], call=2, count=2, stderr=False),
            _event(TOOLS["table"], call=3, count=0, stderr=True),
        ],
    }


@pytest.mark.parametrize("history", ["messages", "conversation_history", "both"])
@pytest.mark.parametrize(
    "text",
    [
        '{"root_causes":[{"object":"sensitive-value-for-blinding"}]}',
        '{"root_causes":[broken',
        "unstructured private-token",
        '```json\n{"root_causes":[]}\n```\nprivate-token',
    ],
)
def test_decisions_labels_and_private_annotations_cannot_change_projection(history, text):
    raw = _raw([_table()])
    expected = _project(raw)
    raw["result"] = raw["messages"][-1]["content"] = text
    raw["messages"][0]["content"] = _TOKEN
    raw["messages"][1]["content"] = _TOKEN
    raw["messages"][2]["reasoning"] = _TOKEN
    raw["messages"][-1]["claims"] = [_TOKEN]
    raw["tool_calls"][0].update(source=_TOKEN, suspect=True)
    raw.update(
        grade=_TOKEN,
        passed=True,
        label=_TOKEN,
        diagnosis=_TOKEN,
        flags=[_TOKEN],
        recommendations=[_TOKEN],
        claims=[_TOKEN],
        source=_TOKEN,
        prompt_version=_TOKEN,
    )
    if history != "messages":
        raw["conversation_history"] = deepcopy(raw["messages"])
        if history == "conversation_history":
            del raw["messages"]
    assert expected and _project(raw) == expected


def test_raw_identifiers_selectors_diagnostics_and_response_rows_never_become_labels():
    selector = {"label_selector": _TOKEN, "field_selector": _TOKEN, "namespace": _TOKEN}
    raw = _raw([entry(expr=_TOKEN, error=COMPILE, change=selector, scope=selector), entry("table", rows=1)])
    a = _project(raw)
    other = _raw([entry(expr=".metadata.name", error=DENIED), entry("table", expr=".spec.nodeName", rows=1)])
    assert a == _project(other)
    assert a["events"][0] == _event(TOOLS["jq"], count=0, stderr=True)


def test_never_consult_the_report_reviewer_or_error_locator(monkeypatch):
    from triage import (
        holmes_io,
        query_review,
        tool_localization,
        trajectory,
        turn_replay,
    )

    def unexpected(*_args, **_kwargs):
        pytest.fail("blind history must not depend on a retrospective assessment")

    for module, field in (
        (trajectory, "review"),
        (trajectory, "parse_report"),
        (holmes_io, "diagnosis_block"),
        (turn_replay, "project"),
        (tool_localization, "locate"),
        (tool_localization, "supplement"),
        (query_review, "assess"),
        (query_review, "_classify"),
    ):
        monkeypatch.setattr(module, field, unexpected)
    assert _one(_raw([_table()])) == _event(TOOLS["table"], count=0, stderr=True)


@pytest.mark.parametrize(
    "arguments,kind",
    [
        ("{}", "object"),
        ('{"name":"sensitive-value-for-blinding"}', "object"),
        ("null", "non_object"),
        ("[]", "non_object"),
        ('"private-token"', "non_object"),
        ("17", "non_object"),
        ("false", "non_object"),
        ('{"broken":', "unreadable"),
        ('{"same":1,"same":2}', "unreadable"),
        ("NaN", "unreadable"),
    ],
)
def test_argument_shape_is_not_a_diagnosis_or_a_repair(arguments, kind):
    raw = trace(first=arguments, later=[])
    assert _one(raw) == _event(_LOG, status="error", arguments=kind)


@pytest.mark.parametrize("status", ["success", "no_data", "error", _TOKEN])
def test_unknown_tool_names_and_statuses_are_replaced_independently(status):
    item = entry(rows=3)
    item["tool_name"] = _TOKEN
    item["result"]["status"] = status
    assert _one(_raw([item])) == _event("unknown", status="unknown" if status == _TOKEN else status)


@pytest.mark.parametrize("kind", ["jq", "table"])
@pytest.mark.parametrize("rows,stderr", [(0, None), (1, ""), (2, _TOKEN)])
def test_stderr_is_only_a_presence_bit_even_if_there_are_rows(kind, rows, stderr):
    assert _one(_raw([entry(kind, rows=rows, error=stderr)])) == _event(
        TOOLS[kind], count=rows, stderr=bool(stderr)
    )


@pytest.mark.parametrize("kind", ["table", "jq"])
@pytest.mark.parametrize(
    "change",
    [
        "count_missing",
        "boolean",
        "float",
        "negative",
        "huge",
        "extra_row",
        "rows_type",
        "no_stderr",
        "list_stderr",
        "duplicate",
        "invalid",
    ],
)
def test_consistent_but_invalid_payload_hides_counts_without_changing_the_recorded_call(kind, change):
    item = entry(kind)
    data = json.loads(item["result"]["data"])
    count, rows = ("count", "rows") if kind == "table" else ("matches_found", "results")
    if change == "count_missing":
        del data[count]
    elif change == "boolean":
        data[count] = False
    elif change == "float":
        data[count] = 0.0
    elif change == "negative":
        data[count] = -1
    elif change == "huge":
        data[count] = 10**40
    elif change == "extra_row":
        data[rows].append(_TOKEN)
    elif change == "rows_type":
        data[rows] = {}
    elif change == "no_stderr":
        del data["stderr"]
    elif change == "list_stderr":
        data["stderr"] = []
    body = json.dumps(data)
    if change == "duplicate":
        body = '{"stderr":"private-token",' + body[1:]
    elif change == "invalid":
        body = body[:-1]
    item["result"]["data"] = body
    assert _one(_raw([item])) == _event(TOOLS[kind])


@pytest.mark.parametrize("where", ["call", "result", "message"])
@pytest.mark.parametrize(
    "patch",
    [
        {"images": [_TOKEN]},
        {"error": _TOKEN},
        {"status": "no_data"},
        {"return_code": False},
        {"return_code": 1},
    ],
)
def test_only_the_archived_status_is_reported_when_optional_counts_have_conflicting_evidence(where, patch):
    raw = _raw([entry(rows=2)])
    call = raw["tool_calls"][0]
    {"call": call, "result": call["result"], "message": raw["messages"][3]}[where].update(patch)
    status = call["result"]["status"]
    assert _one(raw) == _event(TOOLS["jq"], status=status)


@pytest.mark.parametrize(
    "damage",
    [
        "no_echo",
        "bare",
        "no_name",
        "wrong_echo",
        "header_id",
        "header_tool",
        "extra_header",
        "missing_body",
        "wrong_body",
        "trailing",
        "missing_params",
        "wrong_params",
        "duplicate_header",
    ],
)
def test_mismatched_query_evidence_only_removes_that_events_optional_fields(damage):
    raw = _raw([_table(), entry(rows=1)])
    msg = raw["messages"][4]  # The two tool replies were returned in reverse order.
    result = raw["tool_calls"][0]["result"]
    text = msg["content"]
    if damage == "no_echo":
        msg["content"] = text.split("\n", 1)[1]
    elif damage == "bare":
        msg["content"] = result["data"]
    elif damage == "no_name":
        del msg["name"]
    elif damage == "wrong_echo":
        msg["content"] = text.replace(_INDEX, _TOKEN, 1)
    elif damage == "header_id":
        msg["content"] = text.replace(msg["tool_call_id"], _TOKEN, 1)
    elif damage == "header_tool":
        msg["content"] = text.replace(TOOLS["table"], TOOLS["jq"], 1)
    elif damage == "extra_header":
        msg["content"] = text.replace('{"tool_name":', '{"added":true,"tool_name":', 1)
    elif damage == "missing_body":
        del result["data"]
    elif damage == "wrong_body":
        result["data"] = result["data"].replace("index 9", "index 4")
    elif damage == "trailing":
        msg["content"] += " "
    elif damage == "missing_params":
        del result["params"]
    elif damage == "wrong_params":
        result["params"]["columns"] = _TOKEN
    else:
        msg["content"] = text.replace('{"tool_name":', '{"tool_name":"other","tool_name":', 1)
    assert _project(raw)["events"] == [
        _event(TOOLS["table"]),
        _event(TOOLS["jq"], call=2, count=1, stderr=False),
    ]


@pytest.mark.parametrize("kind", ["jq", "table"])
def test_stderr_and_count_are_observations_even_when_the_response_scope_is_not_interpretable(kind):
    item = entry(kind, rows=1, error=" \t\n")
    body = json.loads(item["result"]["data"])
    body["scope"] = {"private": _TOKEN}
    item["result"]["data"] = json.dumps(body, indent=2)
    raw = _raw([item])
    raw["messages"][3]["content"] = raw["messages"][3]["content"].replace("\n", "\r\n")
    assert _one(raw) == _event(TOOLS[kind], count=1, stderr=False)


@pytest.mark.parametrize(
    "damage",
    [
        "no_request",
        "no_reply",
        "no_archive",
        "duplicate_request",
        "duplicate_reply",
        "duplicate_archive",
        "unmatched_request",
        "unmatched_reply",
        "premature",
        "request_name",
        "reply_name",
        "archive_name",
        "empty_id",
        "unexpected_role",
        "after_final",
        "nonterminal",
        "final_tool_call",
        "refusal",
        "no_result",
    ],
)
def test_an_ambiguous_timeline_is_rejected_as_a_whole(damage):
    raw = _raw([entry()], [_table()])
    messages = raw["messages"]
    request = messages[2]["tool_calls"][0]
    reply = messages[3]
    call = raw["tool_calls"][0]
    if damage == "no_request":
        del messages[2]["tool_calls"]
    elif damage == "no_reply":
        del messages[3]
    elif damage == "no_archive":
        del raw["tool_calls"][0]
    elif damage == "duplicate_request":
        messages[2]["tool_calls"].append(deepcopy(request))
    elif damage == "duplicate_reply":
        messages.insert(4, deepcopy(reply))
    elif damage == "duplicate_archive":
        raw["tool_calls"].append(deepcopy(call))
    elif damage == "unmatched_request":
        request["id"] = _TOKEN
    elif damage == "unmatched_reply":
        reply["tool_call_id"] = _TOKEN
    elif damage == "premature":
        messages[2], messages[3] = messages[3], messages[2]
    elif damage == "request_name":
        request["function"]["name"] = _TOKEN
    elif damage == "reply_name":
        reply["name"] = _TOKEN
    elif damage == "archive_name":
        call["tool_name"] = _TOKEN
    elif damage == "empty_id":
        request["id"] = reply["tool_call_id"] = call["tool_call_id"] = " "
    elif damage == "unexpected_role":
        messages[0]["role"] = _TOKEN
    elif damage == "after_final":
        messages.append(messages.pop(3))
    elif damage == "nonterminal":
        messages[-1]["finish_reason"] = "length"
    elif damage == "final_tool_call":
        messages[-1]["tool_calls"] = [deepcopy(request)]
    elif damage == "refusal":
        messages[-1]["refusal"] = _TOKEN
    else:
        del raw["result"]
    assert _project(raw) is None


@pytest.mark.parametrize(
    "patch",
    [
        {"record_only": True},
        {"error": _TOKEN},
        {"finish_reason": "length"},
        {"metadata": {"holmes_exit": 1}},
        {"num_compactions": 1},
        {"num_compactions": False},
        {"num_compactions": 0.0},
        {"num_llm_calls": 1},
        {"num_llm_calls": 2.0},
        {"num_llm_calls": True},
        {"num_llm_calls": "2"},
        {"conversation_history": []},
        {"result": _TOKEN},
        {"result": ""},
    ],
)
def test_failed_run_conflicting_envelope_or_unverifiable_counters(patch):
    assert _project({**_raw([_table()]), **patch}) is None


def test_transcript_aliases_must_agree_even_on_type_and_hidden_content():
    raw = _raw([_table()])
    raw["messages"][3]["return_code"] = 0
    raw["conversation_history"] = deepcopy(raw["messages"])
    raw["conversation_history"][3]["return_code"] = False
    assert raw["messages"] == raw["conversation_history"]
    assert _project(raw) is None
    raw["conversation_history"] = deepcopy(raw["messages"])
    raw["conversation_history"][0]["content"] = _TOKEN
    assert _project(raw) is None


@pytest.mark.parametrize("raw", [None, [], {}, "private-token", {"messages": [False]}, {"result": "text"}])
def test_unknown_shapes_or_absent_history_cannot_be_reviewed(raw):
    assert _project(raw) is None
