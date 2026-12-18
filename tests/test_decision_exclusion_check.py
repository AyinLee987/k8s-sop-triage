"""The decision sees the verified empty page, never the reply to the new request."""

import json
from copy import deepcopy

import pytest
from test_decision_observer import _choose, _inspect, _new, _plain, _tools
from test_decision_stream import _run
from test_dispatch_budget import _prefix, _reduced, _service
from test_log_selection_observer import _history, empty

from scripts import decision_coverage, decision_signal_gain
from triage import decision_review, log_arguments, tool_evidence

_BEFORE = ("no_data", empty(100, 100, 98, filter=None))
_AFTER = ("no_data", empty(103, 103, 102, filter=None, start_time="-30", limit=5))
_OTHER = ("no_data", empty(10, 10, 0, filter=None, pod_name="frontend-opaque-2"))


def _pending(*pages, **changes):
    prefix = _history(*pages, _AFTER)[:-1]
    fn = prefix[-1]["tool_calls"][0]["function"]
    fn["arguments"] = json.dumps({**json.loads(fn["arguments"]), **changes})
    return prefix


def _check(prefix):
    original = deepcopy(prefix)
    note = decision_review.review(prefix)
    assert note["state"] == "tools"
    assert original == prefix
    assert note == decision_review.review(tuple(prefix))
    assert not any(
        s in json.dumps(note)
        for s in ("private", "opaque", "frontend-", "boutique", "tool_call_id", "2026-", "namespace", "pod_name")
    )
    return note


def test_exclusion_check_extends_context_only_and_precedes_the_new_reply():
    prefix = _pending(_BEFORE)
    note = _check(prefix)
    (item,) = note["exclusion_check"]
    assert item == {
        "position": 1,
        "issued": 2,
        "prior": 1,
        "matched": 100,
        "excluded": 98,
        "advice": item["advice"],
    }
    assert "不能据此判断本次是否有数据" in item["advice"]
    assert not note["notices"] and note["candidate"]["state"] == "none"
    wire = json.dumps(prefix).encode() + b"\n"
    assert _run(wire, limit=len(wire)) == [note]
    _, _, signals = decision_coverage._signals(prefix, "")
    assert signals["observer"] and not signals["tool_preview"]
    first = _check(prefix[:1])
    done = decision_review.review([*prefix[:-1], {"role": "assistant", "content": "done"}])
    assert all("exclusion_check" not in n for n in (first, done))
    events = decision_signal_gain._observe([first, note, {**done, "turn": 3}])
    assert events["first"]["context"] == 2


@pytest.mark.parametrize("compacted", [False, True])
def test_observer_exposes_the_context_only_for_unchanged_uncompressed_history(compacted):
    prefix = _pending(_BEFORE)
    actor = _new()
    for i in (0, 2):
        model = _plain(prefix[i])
        _inspect(actor, model)
        _choose(actor, prefix[:i], model, tools=_tools(), compacted=bool(i and compacted))
        if not i:
            assert "exclusion_check" not in actor.latest
    if compacted:
        assert actor.latest is None
    else:
        assert actor.latest == _check(prefix)
        assert "exclusion_check" in actor.latest


@pytest.mark.parametrize(
    "change",
    [
        {"exclude_filter": None},
        {"exclude_filter": "null|other"},
        {"exclude_filter": "NULL"},
        {"namespace": "other"},
        {"pod_name": "frontend-opaque-2"},
        {"filter": "null"},
        {"end_time": "null"},
        {"limit": -1},
        {"start_time": "-60", "limit": 10},
    ],
)
def test_no_additional_warning_for_other_targets_filters_or_covered_positions(change):
    note = _check(_pending(_BEFORE, **change))
    assert "exclusion_check" not in note


@pytest.mark.parametrize("role", ["user", "system", "developer"])
def test_do_not_reuse_observations_after_a_new_instruction(role):
    prefix = _pending(_BEFORE)
    prefix.insert(-1, {"role": role, "content": "private"})
    assert "exclusion_check" not in _check(prefix)


def test_lookup_survives_an_unrelated_page_but_never_a_new_unverified_page_for_the_target():
    prefix = _pending(_BEFORE, _OTHER)
    (check,) = _check(prefix)["exclusion_check"]
    assert (check["issued"], check["prior"]) == (3, 1)
    for newer in [
        ("no_data", empty(40, 40, 0, filter=None)),
        ("no_data", empty(40, 40, 38, multi=True, filter=None)),
    ]:
        assert "exclusion_check" not in _check(_pending(_BEFORE, newer))
    prefix = _pending(_BEFORE, _BEFORE)
    prefix[-2]["status"] = "success"
    assert "exclusion_check" not in _check(prefix)


def test_only_verified_missing_namespace_can_rule_out_a_page_after_unparseable_arguments():
    prefix = _pending(_BEFORE, _OTHER)
    request = prefix[2]["tool_calls"][0]
    request["function"]["arguments"] = "{"
    assert "exclusion_check" not in _check(prefix)
    meta = {"tool_name": "fetch_pod_logs", "tool_call_id": request["id"]}
    text = tool_evidence._META + json.dumps(meta) + "\n\n" + log_arguments._MISSING + ":\n\n"
    reply = prefix[3]
    reply.update(content=text, status="error")
    assert _check(prefix)["exclusion_check"][0]["prior"] == 1
    for field, value in [
        ("status", "success"),
        ("content", text.split("\n\n", 1)[1]),
        ("content", text + "extra"),
        ("content", text.replace("fetch_pod_logs", "other")),
    ]:
        alternate = deepcopy(prefix)
        alternate[3][field] = value
        assert "exclusion_check" not in _check(alternate)


def test_independent_column_draft_no_longer_appears_isolated():
    table = _prefix([_service()], [_reduced()])
    prefix = _pending(_BEFORE)
    table[-1]["tool_calls"] += prefix[-1]["tool_calls"]
    messages = [*table[:2], *prefix[:-1], *table[2:]]
    note = _check(messages)
    assert note["exclusion_check"][0]["position"] == 2
    assert note["candidate"] == {
        "state": "candidate",
        "kind": "table_fields",
        "position": 1,
        "sibling_notices": 1,
    }
    _, _, flags = decision_coverage._signals(messages, "")
    assert not flags["isolated_fields"] and flags["tool_preview"]


def test_parallel_predecessors_and_pending_siblings_must_be_unambiguous():
    prefix = _history(_BEFORE, _BEFORE, batch=2)
    prefix += _pending(_BEFORE, _OTHER)[-1:]
    assert "exclusion_check" not in _check(prefix)
    prefix = _pending(_BEFORE)
    sibling = deepcopy(prefix[-1]["tool_calls"][0])
    sibling["id"] = "sibling"
    prefix[-1]["tool_calls"].insert(0, sibling)
    assert "exclusion_check" not in _check(prefix)
    args = json.loads(sibling["function"]["arguments"])
    sibling["function"]["arguments"] = json.dumps({**args, "pod_name": "frontend-opaque-2"})
    (note,) = _check(prefix)["exclusion_check"]
    assert (note["issued"], note["position"], note["prior"]) == (3, 2, 1)


def test_reverse_arrivals_and_reverse_pending_order_keep_independent_positions():
    other = ("no_data", empty(30, 30, 27, filter=None, pod_name="frontend-opaque-2"))
    prefix = _history(_BEFORE, other, batch=2)
    pending = _pending(_BEFORE, other)[-1]
    sibling = deepcopy(pending["tool_calls"][0])
    sibling["id"] = "sibling"
    args = json.loads(sibling["function"]["arguments"])
    sibling["function"]["arguments"] = json.dumps({**args, "pod_name": "frontend-opaque-2"})
    pending["tool_calls"].insert(0, sibling)
    notes = _check([*prefix, pending])["exclusion_check"]
    assert [(n["issued"], n["position"], n["prior"], n["excluded"]) for n in notes] == [
        (3, 1, 2, 27),
        (4, 2, 1, 98),
    ]
