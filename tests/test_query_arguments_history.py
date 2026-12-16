"""Only synthetic V4 calls. A kind error can precede any Kubernetes query."""

import json
from copy import deepcopy

import pytest
from test_coach_experiment import _empty_kind
from test_query_arguments import _FILTER, _LABEL, broken
from test_query_comparison import COMPILE, KIND, MISSING, SELECTOR, entry
from test_query_visibility import PRIVATE
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET

from triage import tool_evidence

_FIELDS = {"table": "filter_pattern", "jq": "label_selector"}


def _history(*turns):
    """A string represents one malformed request; other entries are ordinary controls."""
    batches = [[entry(q) if isinstance(q, str) else q for q in batch] for batch in turns]
    raw = _raw(*batches)
    for number, q in enumerate(q for batch in turns for q in batch):
        if not isinstance(q, str):
            continue
        call = raw["tool_calls"][number]
        request, reply = _messages(raw, number)
        request["function"]["arguments"] = broken(q)
        result = call["result"] = _empty_kind(q)["tool_calls"][0]["result"]
        meta = {k: call[k] for k in ("tool_name", "tool_call_id")}
        reply["content"] = tool_evidence._META + json.dumps(meta) + result["data"]
    return raw


def _messages(raw, number):
    cid = raw["tool_calls"][number]["tool_call_id"]
    (request,) = (q for m in raw["messages"] for q in m.get("tool_calls", []) if q["id"] == cid)
    (reply,) = (m for m in raw["messages"] if m.get("tool_call_id") == cid)
    return request, reply


def _control(tool, *, expr=".metadata.name", rows=0, error=None, **changes):
    params = {"filter_pattern": _FILTER} if tool == "table" else {"label_selector": _LABEL}
    params.update(changes)
    scope = {k: v for k, v in params.items() if k in ("field_selector", "label_selector", "namespace")}
    if tool == "jq":
        scope["resource"] = params.get("kind", "pods")
    return entry(tool, expr=expr, rows=rows, error=error, change=params, scope=scope)


def _inspect(raw, state="ready"):
    from triage import query_arguments

    before = deepcopy(raw)
    view = query_arguments.inspect(raw)
    assert raw == before and view == {"version": 1, "state": state, "rows": view["rows"]}
    text = json.dumps(view, allow_nan=False, ensure_ascii=False)
    for marker in (
        _FILTER,
        _LABEL,
        SECRET,
        PRIVATE,
        KIND,
        MISSING,
        "tool_call_id",
        "tool_call_metadata",
        "private-",
        "namespace",
        "boutique",
        ".metadata",
        ".spec.",
        "kubernetes_",
        "jq_expr",
        "params",
        "preview",
    ):
        assert marker not in text
    for row in view["rows"]:
        assert row.keys() == {"call", "turn", "visible_from", "kind", "field", "earlier", "later"}
        for link in row["later"]:
            assert link.keys() == {"call", "turn", "visible_from", "relation", "category"}
            assert row["visible_from"] <= link["turn"] < link["visible_from"]
    return view["rows"]


def _later(number, turn, relation="exact", category="empty"):
    return {"call": number, "turn": turn, "visible_from": turn + 1, "relation": relation, "category": category}


@pytest.mark.parametrize("kind", _FIELDS)
@pytest.mark.parametrize("coach", [True, False])
def test_the_failure_is_evidence_even_without_a_retry_or_a_coach_hint(kind, coach):
    raw = _empty_kind(kind)
    raw["messages"][2]["tool_calls"][0]["function"]["arguments"] = broken(kind)
    if not coach:
        del raw["coach_feedback_mode"]
    assert _inspect(raw) == [
        {
            "call": 1,
            "turn": 1,
            "visible_from": 2,
            "kind": kind,
            "field": _FIELDS[kind],
            "earlier": [],
            "later": [],
        }
    ]


@pytest.mark.parametrize("kind", _FIELDS)
def test_id_join_and_turn_boundary_separate_concurrent_exact_from_changed_projections(kind):
    other = "jq" if kind == "table" else "table"
    changed = _control(kind, expr=".spec.private-value", rows=1)
    raw = _history([kind, _control(kind), changed], [_control(other), changed], [_control(kind)])
    raw["tool_calls"].reverse()
    raw["conversation_history"] = deepcopy(raw["messages"])
    (row,) = _inspect(raw)
    assert (row["call"], row["turn"], row["visible_from"], row["earlier"]) == (6, 1, 2, [5])
    assert row["later"] == [_later(2, 2, "changed_projection", "nonempty"), _later(1, 3)]


@pytest.mark.parametrize("kind", _FIELDS)
def test_already_issued_control_is_ineligible_even_when_its_reply_follows_the_error(kind):
    raw = _history([kind], [_control(kind)], [_control(kind, rows=1)])
    messages = raw["messages"]
    messages[3], messages[4] = messages[4], messages[3]
    (row,) = _inspect(raw)
    assert row["visible_from"] == 3 and row["earlier"] == [2]
    assert row["later"] == [_later(3, 3, category="nonempty")]


@pytest.mark.parametrize(
    "kind,diagnostic,category", [("table", SELECTOR, "selector"), ("jq", COMPILE, "jq_syntax")]
)
def test_an_exact_retry_can_still_fail_inside_a_successful_tool_reply(kind, diagnostic, category):
    raw = _history([kind], [_control(kind, error=diagnostic)])
    fn = _messages(raw, 1)[0]["function"]
    fn["arguments"] = json.dumps(dict(reversed(json.loads(fn["arguments"]).items())), indent=2)
    (row,) = _inspect(raw)
    assert row["later"] == [_later(2, 2, category=category)]


@pytest.mark.parametrize("kind", _FIELDS)
def test_a_new_target_or_another_change_alongside_the_projection_is_not_a_control(kind):
    raw = _history(
        [kind],
        [_control(kind, kind="services"), _control(kind, namespace="elsewhere")],
        [_control(kind, field_selector="metadata.name=private-value", expr=".spec.type")],
        [_control(kind, **{_FIELDS[kind]: "private-other"})],
    )
    (row,) = _inspect(raw)
    assert row["later"] == []


@pytest.mark.parametrize("kind", _FIELDS)
@pytest.mark.parametrize(
    "damage",
    [
        "parsed",
        "unsupported",
        "params",
        "no_params",
        "bare",
        "echo",
        "wrong_id",
        "wrong_tool",
        "body_mismatch",
        "scope",
        "warning",
        "rows",
        "not_empty",
    ],
)
def test_missing_evidence_of_a_parse_failure_skips_only_that_call(kind, damage):
    raw = _history([kind, kind])
    req, reply = _messages(raw, 0)
    result = raw["tool_calls"][0]["result"]
    body = json.loads(result["data"])
    if damage == "parsed":
        req["function"]["arguments"] = json.dumps(_control(kind)["result"]["params"])
    elif damage == "unsupported":
        req["function"]["arguments"] = '{"kind":'
    elif damage == "params":
        result["params"] = {"kind": "pods"}
    elif damage == "no_params":
        del result["params"]
    elif damage == "bare":
        reply["content"] = result["data"]
    elif damage == "echo":
        reply["content"] = tool_evidence._ECHO + "{}" + tool_evidence._END + reply["content"]
    elif damage == "wrong_id":
        reply["content"] = reply["content"].replace(req["id"], "private-other")
    elif damage == "wrong_tool":
        reply["content"] = reply["content"].replace(req["function"]["name"], "private-other")
    elif damage == "body_mismatch":
        result["data"] += " "
    else:
        if damage == "scope":
            body["scope"] = {"namespace": "boutique", "field_selector": None, "label_selector": None}
        elif damage == "warning":
            body["stderr"] = "warning: " + body["stderr"]
        elif damage == "rows":
            if kind == "jq":
                body.update(results=[PRIVATE], matches_found=1, total_items_processed=1)
            else:
                body.update(rows=[PRIVATE], count=1)
        elif kind == "jq":
            body["total_items_processed"] = 1
        else:
            body["header"] = "N"
        reply["content"] = reply["content"].removesuffix(result["data"]) + json.dumps(body)
        result["data"] = json.dumps(body)
    assert [r["call"] for r in _inspect(raw)] == [2]


@pytest.mark.parametrize("which", [0, 1], ids=["failure", "retry"])
@pytest.mark.parametrize("where", ["call", "reply", "result"])
@pytest.mark.parametrize(
    "patch",
    [{"status": "error"}, {"error": "private-error"}, {"return_code": False}, {"images": ["private-image"]}],
)
def test_conflicting_status_or_competing_evidence_blocks_only_the_damaged_link(which, where, patch):
    raw = _history(["table"], [_control("table")])
    call = raw["tool_calls"][which]
    parts = {"call": call, "reply": _messages(raw, which)[1], "result": call["result"]}
    parts[where].update(patch)
    assert _inspect(raw) == (
        []
        if which == 0
        else [
            {
                "call": 1,
                "turn": 1,
                "visible_from": 2,
                "kind": "table",
                "field": "filter_pattern",
                "earlier": [],
                "later": [],
            }
        ]
    )


@pytest.mark.parametrize(
    "damage", ["bare", "no_echo", "wrong_echo", "wrong_params", "mismatch", "notes", "unknown"]
)
def test_retry_confirmation_requires_the_real_echo_archive_and_recognized_outcome(damage):
    raw = _history(["jq"], [_control("jq", rows=1)], [_control("jq")])
    _, reply = _messages(raw, 1)
    result = raw["tool_calls"][1]["result"]
    if damage == "bare":
        reply["content"] = result["data"]
    elif damage == "no_echo":
        reply["content"] = reply["content"].partition("\n")[2]
    elif damage == "wrong_echo":
        reply["content"] = reply["content"].replace(_LABEL, "private-other", 1)
    elif damage == "wrong_params":
        result["params"]["label_selector"] = "private-other"
    elif damage == "mismatch":
        result["data"] += " "
    else:
        body = json.loads(result["data"])
        if damage == "notes":
            body["notes"] = ["private-note"]
        else:
            body.update(stderr="private-warning", results=[], matches_found=0)
        reply["content"] = reply["content"].removesuffix(result["data"]) + json.dumps(body)
        result["data"] = json.dumps(body)
    (row,) = _inspect(raw)
    assert row["later"] == [_later(3, 3)]


@pytest.mark.parametrize("damage", ["aliases", "version", "finish", "compacted", "turns"])
def test_unverified_investigations_abstain_instead_of_reporting_no_problems(damage):
    raw = _history(["table"], [_control("table")])
    if damage == "aliases":
        raw["conversation_history"] = deepcopy(raw["messages"])
        raw["conversation_history"][1]["content"] = "private-other"
    elif damage == "version":
        raw["prompt_version"] = "v3"
    elif damage == "finish":
        raw["finish_reason"] = "length"
    elif damage == "compacted":
        raw["num_compactions"] = 1
    else:
        raw["num_llm_calls"] = 2
    assert _inspect(raw, "abstain") == []


def test_two_parallel_label_errors_match_only_their_own_tools_even_with_identical_filters():
    raw = _history(
        ["table", "jq"],
        [_control("jq", rows=1), _control("table", label_selector=_LABEL, filter_pattern=None)],
    )
    _messages(raw, 0)[0]["function"]["arguments"] = broken("table", "label_selector")
    raw["conversation_history"] = raw.pop("messages")
    rows = _inspect(raw)
    assert len(rows) == 2
    assert all(r["field"] == "label_selector" and not r["earlier"] for r in rows)
    assert {r["call"]: r["later"] for r in rows} == {
        1: [_later(4, 2)],
        2: [_later(3, 2, category="nonempty")],
    }


@pytest.mark.parametrize(
    "part, extra",
    [
        ("function", {"data": PRIVATE}),
        ("request", {"images": [PRIVATE]}),
        ("call", {"data": PRIVATE}),
        ("call", {"role": "assistant"}),
        ("reply", {"tool_name": "private-other"}),
        ("reply", {"data": PRIVATE}),
        ("result", {"tool_call_id": "private-other"}),
        ("result", {"tool_name": "private-other"}),
    ],
)
def test_a_matching_inner_header_cannot_override_another_identity_or_payload(part, extra):
    raw = _history(["jq"])
    request, reply = _messages(raw, 0)
    call = raw["tool_calls"][0]
    parts = {
        "request": request,
        "function": request["function"],
        "call": call,
        "result": call["result"],
        "reply": reply,
    }
    parts[part].update(extra)
    assert _inspect(raw) == []
