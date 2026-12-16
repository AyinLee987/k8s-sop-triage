"""Tool-only evidence on synthetic complete histories with an unusable final diagnosis."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import BAD_IP, IP, query
from test_log_arguments import ERR, SECRET, broken, trace
from test_query_comparison import DENIED, entry
from test_tool_localization_log import _combined
from test_tool_localization_query import _INDEX, _raw

from triage import log_arguments, tool_localization, trajectory

_MALFORMED = '{"root_causes": [private-final-marker}'
_NONFINAL = '```json\n{"root_causes":[]}\n```\nprivate-final-marker'
_REASONS = [(_MALFORMED, "malformed_report"), (_NONFINAL, "nonfinal_report")]


def _answer(record, text=_MALFORMED):
    raw = deepcopy(record)
    raw["finish_reason"] = "stop"
    raw["result"] = raw["messages"][-1]["content"] = text
    return raw


def _check(raw):
    original = deepcopy(raw)
    found = tool_localization.supplement(raw)
    assert raw == original
    text = json.dumps(found, ensure_ascii=False, allow_nan=False)
    for token in (
        SECRET,
        ERR,
        _INDEX,
        IP,
        "private-token",
        "private-final-marker",
        "tool_call_id",
        "namespace",
    ):
        assert token not in text
    return found


@pytest.mark.parametrize("text,reason", _REASONS)
@pytest.mark.parametrize("order", ["parallel", "delayed", "sequential"])
@pytest.mark.parametrize("alias", ["messages", "conversation_history", "both"])
def test_only_the_terminal_report_changes_and_all_ties_survive(text, reason, order, alias):
    valid = _combined(parallel=order == "parallel", delayed=order == "delayed")
    assert _check(valid) is None
    baseline = tool_localization.locate(valid)
    assert baseline["state"] == "ready"
    raw = _answer(valid, text)
    if alias != "messages":
        raw["conversation_history"] = deepcopy(raw["messages"])
        if alias == "conversation_history":
            del raw["messages"]

    before = trajectory.review(raw)
    assert before["state"] == "abstain"
    assert {r["code"] for r in before["findings"] if r["action"] == "abstain"} == {reason}
    result = _check(raw)
    assert result == {**baseline, "state": "tool_only", "report_reason": reason}
    assert {row["code"] for row in result["hits"]} == {"columns", "log_unquoted"}
    first = [row["call"] for row in result["first"]]
    visible = [row["call"] for row in result["first_visible"]]
    if order == "parallel":
        assert first == visible == [1, 2]
    elif order == "delayed":
        assert first == [2] and visible == [1]
        assert result["first"][0]["visible_from"] == 4
        assert result["first_visible"][0]["visible_from"] == 3
    else:
        assert first == visible == [2]
    assert trajectory.review(raw) == before and trajectory.parse_report(raw) is None
    assert log_arguments.inspect(raw, before) is None
    assert tool_localization.locate(raw) == {
        "state": "abstain",
        "hits": [],
        "first": [],
        "first_visible": [],
        "withheld": {},
    }


def test_endpoint_projection_survives_and_access_denial_is_still_withheld():
    record = _raw([query(IP, err=BAD_IP), entry(error=DENIED)])
    result = _check(_answer(record, _NONFINAL))
    assert result["hits"] == [
        {"call": 1, "turn": 1, "visible_from": 2, "code": "jq_index", "basis": "endpoint_projection"}
    ]
    assert result["withheld"] == {"denied": 1}


def test_a_complete_empty_result_is_different_from_an_unreviewable_history():
    valid = _raw([entry(expr=".items")])
    assert trajectory.review(valid)["state"] == "no_flags"
    assert _check(valid) is None
    result = _check(_answer(valid))
    assert result == {
        "state": "tool_only",
        "report_reason": "malformed_report",
        "hits": [],
        "first": [],
        "first_visible": [],
        "withheld": {},
    }


def test_missing_value_does_not_require_a_later_control():
    result = _check(_answer(trace(broken(replacement=""), later=[])))
    assert result["hits"] == [
        {"call": 1, "turn": 1, "visible_from": 2, "code": "log_missing_value", "basis": "invalid_json"}
    ]


@pytest.mark.parametrize("damage", ["image", "table_echo", "table_archive", "log_header"])
def test_a_damaged_reply_cannot_borrow_support_from_the_other_tool(damage):
    raw = _combined(parallel=True)
    log_reply, table_reply = raw["messages"][1:3]
    if damage == "image":
        log_reply["images"] = ["private-token"]
    elif damage == "log_header":
        log_reply["content"] = ERR + ":\n\n"
    elif damage == "table_echo":
        table_reply["content"] = table_reply["content"].replace(_INDEX, ".metadata.name", 1)
    else:
        raw["tool_calls"][1]["result"]["data"] = "private-token"
    baseline = tool_localization.locate(raw)
    assert [h["code"] for h in baseline["hits"]] == [
        "log_unquoted" if damage.startswith("table") else "columns"
    ]
    assert _check(_answer(raw)) == {**baseline, "state": "tool_only", "report_reason": "malformed_report"}


@pytest.mark.parametrize("text", [_MALFORMED, _NONFINAL])
@pytest.mark.parametrize(
    "patch",
    [
        {"num_compactions": 1},
        {"num_compactions": False},
        {"num_llm_calls": 3.0},
        {"num_llm_calls": 2},
        {"error": "private-token"},
        {"finish_reason": "length"},
        {"record_only": True},
        {"metadata": {"exit": 1}},
        {"conversation_history": []},
        {"cart_feedback_mode": "foreign"},
        {"endpoint_feedback_mode": "foreign"},
        {"result": "private-token"},
    ],
)
def test_report_format_never_overrides_other_reasons_to_withhold(text, patch):
    raw = _answer(_combined(), text)
    assert _check({**raw, **patch}) is None


@pytest.mark.parametrize("damage", ["missing", "duplicate", "premature", "pending", "refusal", "unfinished"])
def test_partial_history_cannot_be_rescued_by_a_second_tool(damage):
    raw = _answer(_combined())
    messages = raw["messages"]
    if damage == "missing":
        del messages[1]
    elif damage == "duplicate":
        messages.insert(2, deepcopy(messages[1]))
    elif damage == "premature":
        messages[0], messages[1] = messages[1], messages[0]
    elif damage == "pending":
        messages[-1]["tool_calls"] = deepcopy(messages[0]["tool_calls"])
    elif damage == "refusal":
        messages[-1]["refusal"] = "private-token"
    else:
        messages[-1]["finish_reason"] = "length"
    assert _check(raw) is None


def test_conflicting_transcript_aliases_fail_even_when_python_compares_them_equal():
    raw = _answer(_combined())
    raw["messages"][1]["return_code"] = 0
    raw["conversation_history"] = deepcopy(raw["messages"])
    raw["conversation_history"][1]["return_code"] = False
    assert raw["messages"] == raw["conversation_history"]
    assert _check(raw) is None


@pytest.mark.parametrize(
    "text",
    ["", "   ", '{"root_causes":[]}', '{"error":"private-token"}', '{"finish_reason":"length"}'],
)
def test_no_supplement_for_valid_reports_or_missing_and_failed_completions(text):
    assert _check(_answer(_combined(), text)) is None


@pytest.mark.parametrize("raw", [None, [], {}, {"messages": [False]}, "private-token"])
def test_unsupported_inputs_are_not_accepted_as_empty_findings(raw):
    assert _check(raw) is None
