"""Detect a pending column drop from the visible prefix alone. No saved results or dispatch."""

import json
from copy import deepcopy

import pytest
from test_query_comparison import entry
from test_table_columns import (
    _CASES,
    _NAME,
    _REDUCED,
    _REPAIRED,
    _SERVICE_ERROR,
    _service,
    _table,
)
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET

from triage import table_columns, table_dispatch


def _prefix(*batches):
    messages = _raw(*batches)["messages"]
    return messages[: -1 - len(batches[-1])]


def _reduced(**options):
    return _table("services", _REDUCED, **options)


def _plan(messages):
    before = deepcopy(messages)
    proposals = table_dispatch.plan(messages)
    assert before == messages and isinstance(proposals, tuple)
    for p in proposals:
        assert isinstance(p, table_columns.Proposal)
        summary = deepcopy(p.summary)
        note = table_dispatch.describe(p.summary)
        assert p.summary == summary and any("\u4e00" <= c <= "\u9fff" for c in note)
        text = note + repr(proposals) + json.dumps(summary, ensure_ascii=False, allow_nan=False)
        for forbidden in (
            SECRET,
            "private-",
            ".metadata.name",
            ".spec.selector.app",
            "SYNTH_1",
            "BIND_9",
            "IMG_B",
            "PORT_27",
            "GROUP29",
            "invalid array index",
            "tool_call_id",
        ):
            assert forbidden not in text
    return proposals


@pytest.mark.parametrize("kind,columns,error,issue,positions,repaired,reduced", _CASES)
@pytest.mark.parametrize("pattern", [None, "", "private-match"])
def test_preserve_aliases_order_and_selectors_or_defer_to_the_operator(
    kind, columns, error, issue, positions, repaired, reduced, pattern
):
    options = {"label": "app=private-app", "field": "metadata.name=private-name", "pattern": pattern}
    source = _table(kind, columns, error=error, **options)
    pending = _table(kind, reduced, **options)
    messages = _prefix([source], [pending])
    (proposal,) = _plan(messages)
    can_preview = issue == "service_columns" and not pattern
    expected = {
        "issued": 2,
        "turn": 2,
        "prior_issued": 1,
        "visible_from": 2,
        "issue": issue,
        "columns": positions,
        "action": "preview" if can_preview else "verify",
    }
    assert {k: proposal.summary[k] for k in expected} == expected
    assert all(type(proposal.summary[k]) is int for k in ("issued", "turn", "prior_issued", "visible_from"))
    if can_preview:
        assert proposal.params == {**pending["result"]["params"], "columns": repaired}
    else:
        assert proposal.params is None


def test_parallel_unrelated_queries_and_reversed_replies_keep_issued_positions():
    messages = _prefix([entry(), _service(), entry()], [entry(), _reduced()])
    (p,) = _plan(messages)
    assert (p.summary["prior_issued"], p.summary["issued"]) == (2, 5)
    assert p.params["columns"] == _REPAIRED
    messages[3:6] = reversed(messages[3:6])
    assert _plan(messages) == (p,)


def test_a_future_error_cannot_justify_a_request_already_in_flight():
    messages = _prefix([_service()], [_reduced()])
    assert _plan(messages[:3]) == _plan(messages[:4]) == ()
    messages.pop(3)
    assert _plan(messages) == ()
    assert _plan(_prefix([_service(), _reduced()])) == ()


def test_success_or_stderr_in_the_pending_reply_cannot_change_a_pre_dispatch_choice():
    batches = [_table("services", _REDUCED, count=12), _table("services", _REDUCED, error=_SERVICE_ERROR)]
    first, second = [_prefix([_service()], [last]) for last in batches]
    assert first == second and _plan(first) == _plan(second)
    assert len(_plan(first)) == 1


@pytest.mark.parametrize(
    "pending",
    [
        _reduced(namespace="other"),
        _reduced(field="metadata.name=private-other"),
        _reduced(label="app=private-other"),
        _reduced(pattern="private-other"),
        _table("endpointslices", _REDUCED),
        _table("services", _NAME),
        _table("services", _REDUCED.replace("OTHER9", "DIFFERENT")),
        _table("services", ",".join(reversed(_REDUCED.split(",")))),
        _table("services", _REPAIRED),
        _service(),
    ],
)
def test_only_the_exact_reduced_projection_is_a_candidate(pending):
    assert _plan(_prefix([_service()], [pending])) == ()


@pytest.mark.parametrize(
    "batches",
    [
        [[_service(), _service()], [_reduced()]],
        [[_service()], [_reduced(), _reduced()]],
        [[_service()], [_table("services", _REPAIRED), _reduced()]],
        [[_service()], [_reduced(), _table("services", _NAME)]],
        [[_service()], [_table("services", _NAME, count=1)], [_reduced()]],
        [[_table("services", _REPAIRED)], [_service()], [_reduced()]],
        [[_reduced()], [_service()], [_reduced()]],
        [[_service()], [_table("services", _REPAIRED, count=1)], [_reduced()]],
    ],
)
def test_do_not_pick_a_preferred_parallel_request_or_duplicate_an_earlier_projection(batches):
    assert _plan(_prefix(*batches)) == ()


@pytest.mark.parametrize("part", ["sent", "source_fn", "reply", "pending", "pending_fn"])
@pytest.mark.parametrize("key", ["tool_call_id", "tool_name", "params", "result"])
def test_competing_identity_or_payload_at_either_end_blocks_a_preview(part, key):
    messages = _prefix([_service()], [_reduced()])
    sent, pending = (messages[i]["tool_calls"][0] for i in (2, 4))
    pieces = {
        "sent": sent,
        "source_fn": sent["function"],
        "reply": messages[3],
        "pending": pending,
        "pending_fn": pending["function"],
    }
    pieces[part][key] = "private-foreign"
    assert _plan(messages) == ()


@pytest.mark.parametrize(
    "changes",
    [
        {"content": _SERVICE_ERROR},
        {"error": "private-damage"},
        {"return_code": False},
        {"status": "error"},
        {"images": ["private-image"]},
        {"name": "another"},
    ],
)
def test_only_a_clean_echoed_diagnostic_can_authorize_the_preview(changes):
    messages = _prefix([_service()], [_reduced()])
    messages[3].update(changes)
    assert _plan(messages) == ()


@pytest.mark.parametrize(
    "damage", ["echo", "metadata", "body", "duplicate_id", "duplicate_json", "pending_type"]
)
def test_request_link_and_argument_json_must_be_unique(damage):
    messages = _prefix([_service()], [_reduced()])
    reply = messages[3]
    pending = messages[4]["tool_calls"][0]
    if damage == "echo":
        reply["content"] = reply["content"].replace("SYNTH_1", "foreign", 1)
    elif damage == "metadata":
        reply["content"] = reply["content"].replace(SECRET, "wrong")
    elif damage == "body":
        reply["content"] += " extra"
    elif damage == "duplicate_id":
        pending["id"] = messages[2]["tool_calls"][0]["id"]
    elif damage == "duplicate_json":
        fn = pending["function"]
        fn["arguments"] = '{"kind":"services",' + fn["arguments"][1:]
    else:
        pending["type"] = "other"
    assert _plan(messages) == ()


@pytest.mark.parametrize("bad", [None, [], {}, [None], [{"role": "assistant", "tool_calls": [{}]}]])
def test_broken_prefix_is_ineligible(bad):
    assert _plan(bad) == ()
