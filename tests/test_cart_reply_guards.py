"""Replay cart failures from a synthetic visible reply only. No archived investigations."""

import json
from copy import deepcopy

import pytest
from test_cart_rpc_rejection import CART, CONVERT, PRIVATE, QUOTE, _pair
from test_log_funnel import POD, page
from test_log_funnel import STAMP as CLOCK
from test_log_stages import record
from test_turn_replay import project
from test_visible_failures import CODE, METHOD, PATH, REQ, STAMP

from scripts import turn_replay_repro
from triage import cart_rpc_review, trajectory, turn_replay


def _page(*rows, omitted=0):
    shown = len(rows)
    n = shown + omitted
    params, template = page(
        total=n, matched=n, excluded=0, available=n, include=None, exclude=None, limit=shown, window=False
    )
    footer = template.split("\n", shown)[-1].replace(CLOCK, "2026-01-02T14:02:00Z")
    lines = [r if isinstance(r, str) else json.dumps(r) for r in rows]
    return params, "\n".join([*lines, footer])


def _raw(*pages):
    raw = record(*[(params, "\n" + body) for params, body in pages])
    for call, (_, body) in zip(raw["tool_calls"], pages, strict=True):
        call["result"].update(status="success", data=body)
    return raw


def example():
    """One echoed frontend page showing GetQuote failing, followed by a 500."""
    return _raw(_page(*_pair()))


def _events(raw):
    before = deepcopy(raw)
    events = project(raw)
    assert raw == before
    encoded = json.dumps(events, allow_nan=False)
    for secret in (PRIVATE, POD, STAMP, "private-browser", "tool_call_id", "request error", "rpc error:"):
        assert secret not in encoded
    return events


@pytest.mark.parametrize(
    "reason,rpc",
    [
        (CART, "cartservice.GetCart"),
        (QUOTE, "shippingservice.GetQuote"),
        (CONVERT, "currencyservice.Convert"),
        (QUOTE + ": " + CONVERT, "shippingservice.GetQuote"),
    ],
)
def test_first_call_uses_only_visible_rows_and_preserves_line_numbers(reason, rpc):
    pair = _pair(reason)
    raw = _raw(_page("unrelated", *pair, *pair, omitted=17))
    (event,) = _events(raw)
    assert event["response"] == "verified" and "log_plan" not in event
    assert (event["turn"], event["visible_from"]) == (1, 2)
    assert event["cart_reply"] == {
        "shown": 5,
        "omitted": 17,
        "groups": [
            {
                "state": "caller",
                "count": 1,
                "rpc": rpc,
                "code": "Unavailable",
                "error_line": 2,
                "completion_line": 3,
            }
        ],
    }
    assert turn_replay_repro.check(raw)["prefix_checks"] == 2


def test_current_evidence_is_independent_of_the_archive_and_final_diagnosis():
    raw = example()
    (event,) = _events(raw)
    assert event["cart_reply"]["groups"][0]["rpc"] == "shippingservice.GetQuote"
    raw["tool_calls"][0]["result"] = {"status": "error", "data": _page(*_pair(CONVERT))[1]}
    raw["messages"][-1]["content"] = raw["result"] = "invalid"
    assert _events(raw) == [event]


def test_a_visible_conflict_on_a_later_page_cannot_rewrite_earlier_evidence():
    error, done = _pair()
    raw = _raw(_page(error, done), _page({**done, CODE: 200}))
    raw["tool_calls"].reverse()
    # The retrospective check sees the contradiction and can withdraw the pairing.
    assert cart_rpc_review.inspect(raw, trajectory.review(raw)) is None
    later, first = _events(raw)
    assert first["call"] == 2 and first["visible_from"] == 2
    assert first["cart_reply"]["groups"][0]["rpc"] == "shippingservice.GetQuote"
    assert later["visible_from"] == 3 and "cart_reply" not in later
    assert turn_replay_repro.check(raw)["prefix_checks"] == 3


@pytest.mark.parametrize("parallel", [False, True])
def test_two_replies_never_supply_the_two_halves_of_a_pair(parallel):
    error, done = _pair()
    raw = _raw(_page(error), _page(done))
    if parallel:
        first, a, second, b, final = raw["messages"]
        first["tool_calls"].extend(second["tool_calls"])
        raw["messages"] = [first, b, a, final]
    earlier, completion = _events(raw)
    assert "cart_reply" not in earlier
    assert completion["cart_reply"]["groups"] == [{"state": "unpaired", "count": 1, "completion_line": 1}]


@pytest.mark.parametrize(
    "change",
    [
        {"status": "no_data"},
        {"status": "error"},
        {"error": PRIVATE},
        {"return_code": 1},
        {"return_code": False},
        {"name": "different_tool"},
    ],
)
def test_explicit_reply_failure_vetoes_a_page_even_with_a_matching_archive(change):
    raw = example()
    trace = trajectory.review(raw)
    raw["messages"][1].update(change)
    (event,) = turn_replay.project(raw, trace)["events"]
    assert "cart_reply" not in event


@pytest.mark.parametrize(
    "before,after",
    [
        ('"tool_call_id": "0"', '"tool_call_id": "1"'),
        ('"limit": 2', '"limit": 3'),
        ("- Namespace: boutique", "- Namespace: other"),
        (f"- Pod: {POD}", "- Pod: frontend-other"),
        ("Total logs found", "- Container(s): Multiple containers\nTotal logs found"),
        ("Showing all 2 logs", "Showing all 1 logs"),
        ("Total logs found before filtering: 2", "Total logs found before filtering: 1"),
    ],
)
def test_reply_echo_and_single_container_page_counts_must_agree(before, after):
    raw = example()
    msg = raw["messages"][1]
    assert msg["content"].count(before) == 1
    msg["content"] = msg["content"].replace(before, after)
    assert "cart_reply" not in _events(raw)[0]


@pytest.mark.parametrize("damage", ["bare", "clipped", "empty"])
def test_a_verified_archive_does_not_make_an_incomplete_message_usable(damage):
    raw = example()
    msg = raw["messages"][1]
    body = raw["tool_calls"][0]["result"]["data"]
    msg["content"] = {"bare": body, "clipped": msg["content"][:-12], "empty": ""}[damage]
    assert "cart_reply" not in _events(raw)[0]


@pytest.mark.parametrize(
    "change", [{"namespace": "other"}, {"pod_name": "frontend-other"}, {"container": "sidecar"}]
)
def test_conflicting_application_row_source_withholds_the_page(change):
    error, done = _pair()
    raw = _raw(_page({**error, **change}, done))
    assert "cart_reply" not in _events(raw)[0]


@pytest.mark.parametrize("conflict", ["status", "duplicate_key", "reason", "session"])
def test_same_page_conflicts_disqualify_a_request(conflict):
    error, done = _pair()
    extra = {
        "status": {**done, CODE: 200},
        "duplicate_key": json.dumps(done)[:-1] + ', "http.req.id":"other"}',
        "reason": {**error, "error": CART},
        "session": {**done, "session": "other-browser"},
    }[conflict]
    raw = _raw(_page(error, done, extra))
    assert "cart_reply" not in _events(raw)[0]


@pytest.mark.parametrize("issue", ["wrong_id", "order", "severity", "late", "unknown"])
def test_completion_alone_or_an_unrecognized_reason_cannot_assign_an_rpc(issue):
    error, done = _pair()
    rows = {
        "wrong_id": ({**error, REQ: "different"}, done),
        "order": (done, error),
        "severity": ({**error, "severity": "warning"}, done),
        "late": ({**error, "timestamp": STAMP + "042000001Z"}, done),
        "unknown": ({**error, "error": PRIVATE}, done),
    }[issue]
    (fact,) = _events(_raw(_page(*rows)))[0]["cart_reply"]["groups"]
    expected = {"count": 1, "completion_line": 1 if issue == "order" else 2}
    if issue == "unknown":
        assert fact == {**expected, "state": "unrecognized", "error_line": 1}
    else:
        assert fact == {**expected, "state": "unpaired"}


@pytest.mark.parametrize("change", [{METHOD: "POST"}, {PATH: "/cart/checkout"}, {CODE: 503}])
def test_only_get_cart_500_qualifies(change):
    error, done = _pair()
    raw = _raw(_page({**error, **change}, {**done, **change}))
    assert "cart_reply" not in _events(raw)[0]


@pytest.mark.parametrize(
    "field,wrong",
    [("pod_name", "shippingservice-a"), ("pod_name", "another-frontend"), ("namespace", "other")],
)
def test_matching_echo_and_footer_for_the_wrong_source_are_insufficient(field, wrong):
    params, body = _page(*_pair())
    old = params[field]
    raw = _raw(({**params, field: wrong}, body.replace(old, wrong)))
    (event,) = _events(raw)
    assert event["response"] == "verified" and "cart_reply" not in event


def test_late_response_first_appears_after_an_intervening_decision():
    raw = example()
    raw["messages"].insert(1, {"role": "assistant", "content": "waiting"})
    (event,) = _events(raw)
    assert event["turn"] == 1 and event["visible_from"] == 3
    assert event["cart_reply"]["groups"][0]["rpc"] == "shippingservice.GetQuote"
    assert turn_replay_repro.check(raw)["prefix_checks"] == 3
