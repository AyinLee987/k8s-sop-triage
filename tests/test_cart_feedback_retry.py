"""Counterfactual message annotation only. Never execute a request or a saved expression."""

import json
from copy import deepcopy

import pytest
from test_cart_exclusion import example
from test_cart_exclusion_retry import close_window, sample
from test_cart_feedback import Call
from test_cart_reply_guards import _raw
from test_cart_rpc_rejection import CART, PRIVATE, _pair
from test_log_funnel import POD
from test_trajectory_cost import fixture, result
from test_visible_failures import REQ

from scripts import cart_feedback_repro as experiment
from triage import cart_exclusion_retry, tool_evidence
from triage import cart_feedback as feedback


def _message(page):
    raw = _raw(page)
    return page[0], raw["messages"][1]


def _history(*pages):
    raw = _raw(*pages)
    usage = fixture(*([result()] for _ in pages))
    raw.update({k: v for k, v in usage.items() if k not in ("messages", "tool_calls")})
    for message in raw["messages"]:
        message["token_count"] = 10 if message["role"] == "tool" else 4
    for call in raw["tool_calls"]:
        call["result"]["data"] = "\n" + call["result"]["data"]
    return raw


def test_a_single_static_hint_replaces_the_original_without_client_or_body_edits():
    raw = _history(sample())
    before = deepcopy(raw)
    request = raw["messages"][0]["tool_calls"][0]
    call = Call(raw["tool_calls"][0])
    params = call.data["result"]["params"]
    original = call.to_llm_message()
    old, plain = feedback.trial(request, call)
    kind, tagged = feedback.trial(request, call, retry=True)
    assert old == "unpaired" and kind == "ping" and kind not in feedback.CALLERS
    proposed, hint = feedback.suggest(params, original, retry=True)
    assert kind == proposed
    assert all(t in hint for t in ("ping", "shipping", "whole word", "same window", "request ID", "can hide"))
    assert all(
        t not in hint for t in (POD, "health", "PiNg", "synthetic-", "2026-01", "GetQuote", "Convert", PRIVATE)
    )
    assert tool_evidence.only_hint(original, tagged, feedback.KEY, hint)
    assert plain["content"] != tagged["content"]
    assert feedback.suggest(params, tagged, retry=True) is None
    assert feedback.suggest(params, plain, retry=True) is None
    assert raw == before and call.to_llm_message() == original and call.to_client_dict() == raw["tool_calls"][0]


@pytest.mark.parametrize("value", [False, None, "yes", "False", 1])
def test_a_truthy_value_cannot_opt_in(value):
    assert feedback.suggest(*_message(sample()), retry=value)[0] == "unpaired"


@pytest.mark.parametrize(
    "change",
    [
        {"limit": 2},
        {"limit": None},
        {"removed": 0},
        {"closed": False},
        {"include": "request complete"},
        {"include": "zzzz[0-9]|rpc error"},
        {"exclude": "health"},
        {"exclude": "ping|desc"},
        {"exclude": "ping|PiNg"},
        {"exclude": "ping|shipping"},
        {"exclude": "ping|convert"},
        {"exclude": "ping|p.ng"},
    ],
)
def test_no_edit_hint_for_a_failed_precondition(change):
    params, message = _message(sample(**change))
    assert feedback.suggest(params, message, retry=True) == feedback.suggest(params, message)


@pytest.mark.parametrize("extra", ["caller", "unknown", "existing"])
def test_mixed_or_conflicting_evidence_has_priority_over_a_filter_hint(extra):
    error, done = _pair(CART if extra != "unknown" else "unrecognized")
    rows = [done, error] if extra == "existing" else [error, done, {**done, REQ: "another"}]
    args, body = close_window(*example(*rows))
    args["limit"] = 6
    plan = cart_exclusion_retry.plan(args, body)
    assert plan["action"] == ("review" if extra == "existing" else "preview")
    expect = "unpaired" if extra == "existing" else "mixed"
    assert feedback.suggest(*_message((args, body)), retry=True)[0] == expect


@pytest.mark.parametrize(
    "damage", ["header", "name", "body", "status", "request", "params", "duplicate", "serializer"]
)
def test_no_hint_if_original_or_alternative_cannot_be_verified(damage):
    raw = _history(sample())
    request = raw["messages"][0]["tool_calls"][0]
    call = Call(raw["tool_calls"][0])
    render = call.to_llm_message
    if damage == "header":
        call.to_llm_message = lambda **kw: render({feedback.KEY: "untrusted"})
    elif damage == "name":
        call.data["tool_name"] = "other"
    elif damage == "body":
        call.body = call.body.replace("Excluded: 2", "Excluded: 0")
    elif damage == "status":
        call.data["result"]["status"] = "error"
    elif damage == "request":
        request["id"] = "other"
    elif damage == "params":
        call.data["result"]["params"]["limit"] = 9
    elif damage == "duplicate":
        call.to_llm_message = lambda extra_metadata=None: render(
            {**extra_metadata, "unknown": "x"} if extra_metadata else None
        )
    else:
        call.to_llm_message = lambda extra_metadata=None: render(
            {feedback.KEY: "wrong"} if extra_metadata else None
        )
    assert feedback.trial(request, call, retry=True) is None


def test_compare_only_changed_messages_and_count_the_marginal_historical_bytes():
    raw = _history(sample(), sample(limit=2), sample(removed=0))
    raw["tool_calls"].reverse()
    snapshot = deepcopy(raw)
    old = experiment.audit(raw, Call)
    revised = experiment.audit(raw, Call, retry=True)
    assert old["messages"] == revised["messages"] == 3 and raw == snapshot
    (change,) = experiment._compare(old["rows"], revised["rows"])
    assert change["call"] == 3 and change["visible_from"] == 2 and change["appearances"] == 3
    assert change["kind"] == "ping"
    delta = len(feedback._HINTS["ping"].encode()) - len(feedback._HINTS["unpaired"].encode())
    assert change["extra_bytes"] == delta and change["extra_carried_bytes"] == delta * 3
    assert change["added_bytes"] > delta
    assert all(
        s not in json.dumps(change) for s in (POD, "private", "request complete", "health", feedback.KEY)
    )


@pytest.mark.parametrize("change", ["call", "visible_from", "appearances", "run", "kind", "extra", "missing"])
def test_summary_cannot_conceal_a_moved_or_reclassified_hint(change):
    old = {
        "run": "example",
        "call": 1,
        "kind": "unpaired",
        "visible_from": 2,
        "appearances": 2,
        "added_bytes": 112,
    }
    new = {**old, "kind": "ping", "added_bytes": 186}
    after = [{**new, change: "different"}]
    if change == "extra":
        after = [new, new]
    if change == "missing":
        after = []
    with pytest.raises(ValueError):
        experiment._compare([old], after)


@pytest.mark.parametrize("start,end", [("-120", "-60"), ("-60", "0"), ("10", "40")])
def test_relative_window_endpoints_are_not_fixed_anchors(start, end):
    args, text = sample()
    text = text.replace(args["start_time"], start).replace(args["end_time"], end)
    params, message = _message(({**args, "start_time": start, "end_time": end}, text))
    assert feedback.suggest(params, message, retry=True) is None


@pytest.mark.parametrize("field", ["health|ping", "PING", "ping|autoprobe"])
def test_no_raw_branch_or_filter_case_enters_the_suggestion(field):
    params, message = _message(sample(exclude=field))
    kind, text = feedback.suggest(params, message, retry=True)
    assert kind == "ping" and text == feedback._HINTS["ping"]
    assert field not in text


def test_synthetic_policy_controls_do_not_reclassify_mixed_pages(monkeypatch):
    from test_cart_exclusion_repro import _parse
    from test_cart_exclusion_retry_repro import _render

    from scripts import cart_exclusion_retry_repro as controls

    monkeypatch.setattr(controls.original, "_NOISE", 2)
    monkeypatch.setattr(controls.original, "_POD", POD)
    monkeypatch.setattr(controls.original, "_ARGS", {**controls.original._ARGS, "pod_name": POD})
    monkeypatch.setattr(controls.retained, "_parse", _parse)
    monkeypatch.setattr(controls.original, "_render", _render)

    def check(api, page, expect, *, retry):
        params, status, body = page
        assert status == "success"
        assert feedback.suggest(*_message((params, body)), retry=retry)[0] == expect

    monkeypatch.setattr(experiment, "_check_page", check)
    records = experiment._retry_checks(None, None)
    assert [r["case"] for r in records["pairs"] if r["after"] == "ping"] == [
        "quote",
        "convert",
        "probes",
        "word_in_description",
        "health_in_description",
    ]
    assert all(r["before"] == r["after"] == "mixed" for r in records["pairs"][-2:])
