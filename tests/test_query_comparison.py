"""Synthetic controls for visible errors, single-field follow-ups, and costs."""

import json
from copy import deepcopy

import pytest
from test_query_visibility import ERRORS, PRIVATE, TOOLS, _query
from test_trajectory_cost import fixture, result

from scripts import query_exposure
from triage import query_review as qr
from triage import trajectory

DENIED = (
    "kubectl get failed for resource. Error from server (Forbidden): access is forbidden, cannot list resource"
)
SELECTOR = "Error from server (BadRequest): invalid selector"
COMPILE = "jq expression failed. jq: error: syntax error, unexpected token\njq: 1 compile error"
ITERATE = "jq expression failed. jq: error (at <stdin>:1): Cannot iterate over null (null)"
KIND = "Unable to find resource kind"
MISSING = 'error: the server doesn\'t have a resource type ""'


def entry(kind="jq", *, expr="original", error=None, rows=0, scope=None, change=None, notes=None):
    params, text = _query(kind, error)
    params[qr._FIELD[kind]] = "N:" + expr if kind == "table" else expr
    params.update(change or {})
    data = json.loads(text)
    data["scope"].update(scope or {})
    data["notes"] = notes or []
    if kind == "jq":
        data.update(matches_found=rows, total_items_processed=max(rows, 1), results=[{"name": PRIVATE}] * rows)
    else:
        data.update(count=rows, rows=[PRIVATE] * rows)
    return result(json.dumps(data), params, name=TOOLS[kind], size=11)


def history(*turns):
    raw = fixture(*turns)
    stored = {c["tool_call_id"]: c["result"] for c in raw["tool_calls"]}
    for msg in raw["messages"]:
        for req in msg.get("tool_calls", []):
            req["function"]["arguments"] = json.dumps(stored[req["id"]]["params"])
        if msg["role"] == "tool":
            msg["content"] = stored[msg["tool_call_id"]]["data"]
    raw["result"] = raw["messages"][-1]["content"] = '{"root_causes":[]}'
    return raw


def assess(raw):
    return qr.assess(raw, trajectory.review(raw))


@pytest.mark.parametrize(
    "kind,err,code",
    [
        ("jq", DENIED, "denied"),
        ("jq", COMPILE, "jq_syntax"),
        ("jq", ITERATE, "jq_iterate"),
        ("jq", ERRORS["jq"].replace("failed:", "failed."), "jq_index"),
        ("jq", KIND, "kind"),
        ("table", MISSING, "kind"),
        ("table", SELECTOR, "selector"),
        ("table", "error: array index out of bounds: index 4", "columns"),
        ("table", "warning: error: invalid array index 4", "other_stderr"),
        ("table", DENIED, "other_stderr"),
        ("jq", SELECTOR, "other_stderr"),
        ("jq", DENIED + "x" * 9000, "other_stderr"),
    ],
)
def test_classify_only_known_top_level_diagnostics_without_exporting_input(kind, err, code):
    raw = history([entry(kind, error=err)])
    (row,) = assess(raw)
    assert row["category"] == code
    note = qr.inspect(raw, trajectory.review(raw))
    exported = qr.markdown(note) + json.dumps([row, note], ensure_ascii=False)
    assert PRIVATE not in exported and err not in exported


@pytest.mark.parametrize("value", [None, False, 0, {}, [], {"stderr": ERRORS["jq"]}])
def test_a_value_inside_an_array_is_not_an_empty_array(value):
    raw = history([entry(rows=1)])
    response = raw["tool_calls"][0]["result"]
    data = json.loads(response["data"])
    data["results"] = [value]
    raw["messages"][3]["content"] = response["data"] = json.dumps(data)
    assert assess(raw)[0]["category"] == "nonempty"


@pytest.mark.parametrize("bad", ["{", "[]", '{"a":1,"a":2}', '{"a":NaN}', '{"a":1e400}'])
def test_bad_argument_is_flagged_without_attributing_a_target(bad):
    raw = history([entry(error=KIND)])
    call = raw["tool_calls"][0]
    raw["messages"][2]["tool_calls"][0]["function"]["arguments"] = bad
    call["result"]["params"] = {}
    call["result"]["data"] = json.dumps(json.loads(call["result"]["data"]) | {"scope": None})
    meta = {k: call[k] for k in ("tool_name", "tool_call_id")}
    raw["messages"][3]["content"] = "tool_call_metadata=" + json.dumps(meta) + call["result"]["data"]
    (row,) = assess(raw)
    assert not row["args_valid"] and row["category"] == "kind"
    raw["messages"][3]["content"] = call["result"]["data"]
    assert assess(raw)[0]["category"] == "unknown"


def test_three_errors_share_a_single_followup_and_no_new_grade():
    raw = history(
        [entry(error=ERRORS["jq"])],
        [entry(error=ITERATE, expr="second")],
        [entry(error=ITERATE, expr="third")],
        [entry(expr="fourth", rows=12)],
    )
    before = deepcopy(raw)
    trace = trajectory.review(raw)
    assert trace["state"] == "no_flags"
    (group,) = qr.inspect(raw, trace)["groups"]
    assert [r["call"] for r in group["issues"]] == [1, 2, 3]
    assert group["later"] == {"call": 4, "turn": 4, "visible_from": 5, "count": 12, "field": "jq_expr"}
    assert raw == before
    assert [r["exposure"] for r in query_exposure.analyse(raw)] == [44, 33, 22, 11]


@pytest.mark.parametrize("kind", ["jq", "table"])
def test_only_a_subsequent_query_can_compare_with_an_error(kind):
    first = entry(kind, error=ERRORS[kind])
    control = entry(kind, expr="fixed", rows=1)
    for raw in (history([control], [first]), history([first, control])):
        assert not any(row.get("comparison") for row in assess(raw))
    delayed = history([first], [control])
    ms = delayed["messages"]
    ms[3], ms[4] = ms[4], ms[3]
    assert not any(row.get("comparison") for row in assess(delayed))
    with pytest.raises(ValueError):
        query_exposure.analyse(delayed)
    raw = history([first], [control])
    raw["tool_calls"].reverse()
    assert assess(raw)[1]["comparison"]["call"] == 1


@pytest.mark.parametrize(
    "substitute",
    [
        entry(rows=1),
        entry(expr=" original ", rows=1),
        entry(expr="new", rows=0),
        entry(expr="new", rows=1, error="Warning"),
        entry(expr="new", rows=1, notes=["truncated"]),
        entry(expr="new", rows=1, scope={"api_version": "v2"}),
        entry(expr="new", rows=1, scope={"namespace": "other"}, change={"namespace": "other"}),
        entry(expr="new", rows=1, scope={"resource": "deployments"}, change={"kind": "deployments"}),
        entry(expr="new", rows=1, scope={"label_selector": "a=b"}, change={"label_selector": "a=b"}),
        entry("table", expr="new", rows=1),
    ],
)
def test_new_scope_unchanged_request_or_partial_result_cannot_supply_a_control(substitute):
    rows = assess(history([entry(error=ITERATE)], [substitute]))
    assert "comparison" not in rows[0]


def test_earliest_visible_example_wins_even_with_a_delayed_response():
    raw = history(
        [entry(error=ITERATE)], [entry(expr="later", rows=1)], [entry(expr="earlier", rows=2)], [entry(rows=1)]
    )
    ms = raw["messages"]
    ms.insert(-1, ms.pop(5))  # Hold the second call open until after the fourth request.
    assert assess(raw)[0]["comparison"] == {
        "call": 3,
        "turn": 3,
        "visible_from": 4,
        "field": "jq_expr",
        "count": 2,
    }


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_rows_with_warnings_still_have_to_match_the_requested_scope(kind):
    raw = history([entry(kind, rows=1, error="Warning", scope={"namespace": "other"})])
    assert assess(raw)[0]["category"] == "unknown"


@pytest.mark.parametrize(
    "message,category",
    [
        (
            'jq expression failed: jq: error (at <stdin>:1): unrelated issue\n expression: "): Cannot iterate over null"',
            "other_stderr",
        ),
        (ERRORS["jq"].replace('"id"', '"syntax error compile error"'), "jq_index"),
        ('jq expression failed: jq: error: syntax error, expected "compile error"', "other_stderr"),
        (ITERATE + "\nUnrelated warning", "other_stderr"),
    ],
)
def test_quoted_diagnostic_or_second_line_never_overrides_primary_error(message, category):
    raw = history([entry(error=message)], [entry(expr="new", rows=1)])
    assert assess(raw)[0]["category"] == category
    assert bool(assess(raw)[0].get("comparison")) is (category == "jq_index")


def test_a_different_header_does_not_count_as_a_control():
    raw = history([entry("table", error=ERRORS["table"])], [entry("table", expr="other", rows=1)])
    meta = raw["tool_calls"][1]["result"]
    raw["messages"][5]["content"] = meta["data"] = json.dumps(json.loads(meta["data"]) | {"header": "STALE"})
    failed, unrelated = assess(raw)
    assert "comparison" not in failed and unrelated["category"] == "unknown"


@pytest.mark.parametrize(
    "kind,err",
    [
        ("table", 'Error from server (BadRequest): "invalid selector" is not a valid namespace'),
        ("table", 'Error from server (BadRequest): namespace "message: invalid selector: x" rejected'),
        (
            "jq",
            'kubectl get failed with Error from server (BadRequest): invalid selector "Error from server (Forbidden): cannot list resource"',
        ),
        ("jq", 'kubectl get failed for "Error from server (Forbidden): cannot list resource"'),
        ("jq", 'kubectl get failed with Error from server (Forbidden): user "cannot list resource"'),
        ("jq", DENIED + " Error from server (BadRequest): invalid selector"),
        ("jq", DENIED + "\rWARNING"),
    ],
)
def test_quoted_or_conflicting_diagnostics_never_confirm_failure(kind, err):
    raw = history([entry(kind, error=err)])
    assert assess(raw)[0]["category"] == "other_stderr"
    assert query_exposure.analyse(raw)[0]["category"] == "other_stderr"


@pytest.mark.parametrize(
    "field,value",
    [
        ("error", "failed"),
        ("error", 0),
        ("status", "failed"),
        ("status", None),
        ("return_code", 1),
        ("return_code", False),
        ("return_code", "0"),
    ],
)
@pytest.mark.parametrize("where", [3, 5])
def test_conflicting_status_in_visible_message_disqualifies_both_sides_of_comparison(field, value, where):
    raw = history([entry(error=ITERATE)], [entry(expr="new", rows=1)])
    raw["messages"][where][field] = value
    rows = assess(raw)
    assert rows[(where - 3) // 2]["category"] == "unknown"
    assert all("comparison" not in r for r in rows)
    assert [r["exposure"] for r in query_exposure.analyse(raw)] == [22, 11]


@pytest.mark.parametrize(
    "field,value",
    [
        ("num_compactions", 1),
        ("num_compactions", False),
        ("num_compactions", None),
        ("num_llm_calls", 10),
        ("num_llm_calls", 3.0),
        ("num_llm_calls", True),
    ],
)
def test_cannot_label_original_turns_when_history_incomplete(field, value):
    raw = history([entry(error=ITERATE)], [entry(expr="new", rows=1)])
    raw[field] = value
    assert assess(raw) == []
    assert qr.inspect(raw, trajectory.review(raw)) is None


@pytest.mark.parametrize("query", ["original", " original "])
def test_earlier_unchanged_success_blocks_later_expression_attribution(query):
    raw = history([entry(error=ITERATE)], [entry(expr=query, rows=1)], [entry(expr="other", rows=2)])
    assert "comparison" not in assess(raw)[0]
