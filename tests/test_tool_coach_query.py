"""Live query advice from synthetic message prefixes only, without an archive or final answer."""

import json
from copy import deepcopy

import pytest
from test_endpoint_query import ADDRESS, ARRAY, BAD_IP, IP, REQUIRED, query
from test_endpoint_retry import BOTH
from test_query_comparison import COMPILE, DENIED, ITERATE, KIND, SELECTOR, entry
from test_query_visibility import PRIVATE
from test_table_columns import _CASES, _REPAIRED, _service, _table
from test_tool_localization_query import _BAD_EXPR, _raw
from test_tool_localization_query import _table as generic
from test_trajectory_cost import SECRET

_PORT_EDIT = REQUIRED.replace("| {e:", "| . as $slice | {e:").replace(
    "[.ports[] | .port]", "if $slice.ports == null then null else [$slice.ports[] | .port] end"
)
_JOINT_EDIT = (
    BOTH.replace("|{members:", "|. as $slice | {members:")
    .replace(".ip", "")
    .replace("p:.ports", "p:$slice.ports")
)


def _prefix(*turns):
    return _raw(*turns)["messages"][:-1]


def _advise(messages):
    from triage.tool_coach import advise, describe

    original = deepcopy(messages)
    advice = advise(messages)
    assert messages == original and isinstance(advice, tuple)
    public = repr(advice) + json.dumps([item.summary for item in advice], ensure_ascii=False, allow_nan=False)
    summaries = deepcopy([item.summary for item in advice])
    for item in advice:
        explanation = describe(item)
        assert isinstance(explanation, str) and explanation.strip()
        public += explanation
    assert summaries == [item.summary for item in advice]
    for marker in (
        SECRET,
        PRIVATE,
        "private-filter",
        "private-value",
        "SYNTH_1",
        "PORT_27",
        "GROUP29",
        "BIND_9",
        "IMG_B",
        ".metadata.name",
        ".spec.",
        ".items",
        ".endpoints",
        "$slice",
        "jq_expr",
        "invalid array index",
        "Cannot index",
        "Cannot iterate",
        "invalid selector",
        "unexpected token",
    ):
        assert marker not in public
    return advice


def _only(item, code, action, edits):
    (advice,) = _advise(_prefix([item]))
    row = advice.summary
    assert (row["issued"], row["turn"], row["visible_from"]) == (1, 1, 2)
    assert (row["code"], row["action"], row["edits"]) == (code, action, edits)
    return advice


@pytest.mark.parametrize(
    "expression,error,code,edits,proposed",
    [
        (IP, BAD_IP, "jq_index", ["drop_ip"], ADDRESS),
        (REQUIRED, ITERATE, "jq_iterate", ["slice_ports", "preserve_missing"], _PORT_EDIT),
        (BOTH, BAD_IP, "jq_index", ["drop_ip", "slice_ports"], _JOINT_EDIT),
    ],
)
def test_endpoint_repairs_change_only_the_expression(expression, error, code, edits, proposed):
    item = query(expression, err=error)
    advice = _only(item, code, "preview", edits)
    assert advice.params == {**item["result"]["params"], "jq_expr": proposed}


@pytest.mark.parametrize("case", _CASES[:3], ids=["service", "label", "container"])
def test_known_table_positions_preserve_the_exact_requested_scope(case):
    kind, columns, error, issue, positions, repaired, _ = case
    item = _table(kind, columns, error=error, label="app=private-filter", pattern="private-value")
    offer = issue == "service_columns"
    advice = _only(item, "columns", "preview" if offer else "manual", [issue] if offer else [])
    assert advice.summary["columns"] == positions
    if offer:
        assert advice.params == {**item["result"]["params"], "columns": repaired}
    else:
        assert advice.params is None


@pytest.mark.parametrize(
    "item,code",
    [
        (generic(), "columns"),
        (generic(".metadata.name", SELECTOR, field_selector="private-filter=="), "selector"),
        (entry(expr=_BAD_EXPR, error=COMPILE), "jq_syntax"),
    ],
)
def test_an_unambiguous_diagnostic_need_not_have_an_automatic_repair(item, code):
    assert _only(item, code, "manual", []).params is None


@pytest.mark.parametrize(
    "item",
    [
        _table("services", _REPAIRED, count=2),
        _table("services", _REPAIRED),
        _service(namespace="another"),
        entry(expr=_BAD_EXPR, error=DENIED),
        entry(expr=_BAD_EXPR, error=KIND),
        entry(expr=".", error=COMPILE),
        entry(expr=IP, error=BAD_IP),
        query(IP, err=BAD_IP, version="v1"),
        query(ARRAY, err=ITERATE),
        query(IP, err=BAD_IP, notes=["partial"]),
    ],
)
def test_no_advice_for_other_scopes_or_insufficient_evidence(item):
    assert _advise(_prefix([item])) == ()


def test_only_fresh_replies_are_eligible_and_successes_still_take_an_issue_number():
    messages = _prefix([_service()], [_table("services", _REPAIRED, count=1)], [query(IP, err=BAD_IP)])
    assert _advise(messages[:3]) == ()
    (first,) = _advise(messages[:4])
    assert first.summary["issued"] == 1
    assert _advise(messages[:6]) == ()
    (latest,) = _advise(messages)
    row = latest.summary
    assert (row["issued"], row["turn"], row["visible_from"], row["code"]) == (3, 3, 4, "jq_index")


def test_a_delayed_reply_retains_the_original_issue_turn_and_the_actual_visibility_turn():
    system, user, a, late, b, early = _prefix([_service()], [query(IP, err=BAD_IP)])
    prefix = [system, user, a, b, early]
    (seen,) = _advise(prefix)
    assert seen.summary["issued"] == 2
    fresh = _advise([*prefix, late])
    assert sorted((r.summary["issued"], r.summary["turn"], r.summary["visible_from"]) for r in fresh) == [
        (1, 1, 3),
        (2, 2, 3),
    ]


@pytest.mark.parametrize(
    "damage",
    [
        "missing_echo",
        "no_header",
        "wrong_argument",
        "wrong_id",
        "wrong_name",
        "image",
        "competing_data",
        "status",
        "return_code",
    ],
)
def test_query_advice_requires_a_bound_response_and_a_single_text_payload(damage):
    item = query(IP, err=BAD_IP)
    messages = _prefix([item])
    reply = messages[-1]
    echo, remainder = reply["content"].split("\n", 1)
    if damage == "missing_echo":
        reply["content"] = remainder
    elif damage == "no_header":
        reply["content"] = echo + "\n" + item["result"]["data"]
    elif damage == "wrong_argument":
        reply["content"] = reply["content"].replace(IP, ADDRESS, 1)
    elif damage == "wrong_id":
        reply["content"] = reply["content"].replace(reply["tool_call_id"], "other", 1)
    elif damage == "wrong_name":
        reply["name"] = "kubernetes_tabular_query"
    elif damage == "image":
        reply["images"] = [PRIVATE]
    elif damage == "competing_data":
        reply["data"] = PRIVATE
    elif damage == "status":
        reply["status"] = "error"
    else:
        reply["return_code"] = 1
    assert _advise(messages) == ()
