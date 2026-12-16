"""Conflicting frontend identities veto only affected examples at the current cutoff."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import POD, _page, _raw
from test_cart_rpc_rejection import QUOTE
from test_cart_rpc_review import example
from test_endpoint_overlap_review import _exchange
from test_service_projection_guards import base
from test_visible_failures import CODE, PATH, REQ

from triage import cart_request_review, cart_rpc_review, quote_coach


def pair(name):
    return example(QUOTE.replace("Unavailable", "Unimplemented"), name)


def start(row, **changes):
    return {
        **{k: row[k] for k in (REQ, PATH, "session", "http.req.method")},
        "message": "request started",
        **changes,
    }


def config(prefix):
    return prefix + list(_exchange(*base(), "config")[:2])


@pytest.mark.parametrize("position", [0, 1])
def test_explicit_wrong_host_vetoes_pair_in_current_page_and_prefix(position):
    rows = list(pair("request"))
    rows[position]["hostname"] = "another-frontend"
    page = _page(*rows)
    assert cart_rpc_review.reply(*page) is None
    prefix = _raw(page)["messages"][:-1]
    assert not cart_request_review.review(prefix)["requests"]
    assert quote_coach.advise(config(prefix)) is None


@pytest.mark.parametrize(
    "field,value",
    [
        ("session", "other"),
        (PATH, "/"),
        ("http.req.method", "POST"),
        ("hostname", "other"),
        ("pod", "other"),
        ("pod_name", "other"),
        ("container", "other"),
        ("namespace", "other"),
    ],
)
@pytest.mark.parametrize("first", [True, False])
def test_start_disagrees_with_request_before_or_after_the_pair(field, value, first):
    err, done = pair("a")
    bad = _page(start(done, **{field: value}))
    good = _page(err, done)
    pages = [bad, good] if first else [good, bad]
    prefix = _raw(*pages)["messages"][:-1]
    assert bool(quote_coach.advise(prefix[:2])) is (not first)
    assert quote_coach.advise(config(prefix)) is None
    assert not cart_request_review.review(prefix)["requests"]
    assert bool(quote_coach.advise(prefix[:2])) is (not first)


def test_example_switches_to_second_pair_without_claiming_another_request_failed():
    a, b = pair("private-a"), pair("private-b")
    bad = start(a[1], session="other")
    prefix = _raw(_page(*a, *b), _page(bad))["messages"][:-1]
    before = deepcopy(prefix)
    early = quote_coach.advise(prefix[:2])
    assert early["caller"][0]["completion_line"] == 2
    assert quote_coach.advise(prefix) is None
    late = quote_coach.advise(config(prefix))
    assert late["caller"] == [
        {"turn": 1, "visible_from": 2, "issued": 1, "error_line": 3, "completion_line": 4}
    ]
    assert late["receiver"] == late["method_entry"] == "unknown"
    assert "private" not in json.dumps(late)
    assert prefix == before


def test_same_start_and_host_remain_valid_but_cannot_supply_an_error():
    err, done = pair("key")
    e, d = ({**r, "hostname": POD} for r in (err, done))
    s = start(d, hostname=POD)
    prefix = _raw(_page(s, s, d), _page(s, e, d))["messages"][:-1]
    assert quote_coach.advise(prefix[:2]) is None
    assert quote_coach.advise(prefix)["caller"] == [
        {"turn": 2, "visible_from": 3, "issued": 2, "error_line": 2, "completion_line": 3}
    ]


def test_contradictory_completion_is_not_reused_by_the_coach():
    e, d = pair("key")
    prefix = _raw(_page(e, d), _page({**d, CODE: 200}))["messages"][:-1]
    assert quote_coach.advise(prefix[:2])
    assert not quote_coach.advise(config(prefix))


def test_duplicate_key_start_is_not_a_positive_or_an_ignored_event():
    e, d = pair("key")
    bad = json.dumps(start(d))[:-1] + ', "http.req.id": "other"}'
    prefix = _raw(_page(e, d), _page(bad))["messages"][:-1]
    assert quote_coach.advise(prefix[:2])
    assert not quote_coach.advise(config(prefix))


def test_replay_cites_the_surviving_example_on_the_same_page():
    from scripts import quote_coach_replay as replay

    a, b = pair("private-a"), pair("private-b")
    raw = _raw(_page(*a, *b), _page(start(a[1], session="other")))
    question, reply, entry = _exchange(*base(), "config")
    raw["messages"][-1:-1] = [question, reply]
    raw["tool_calls"].append(entry)
    notes = replay.review(raw)["notes"]
    assert [
        (n["decision"], n["caller"][0]["completion_line"], n["caller"][0]["first_reference"]) for n in notes
    ] == [(2, 2, True), (4, 4, True)]


def test_missing_other_page_and_same_page_errors_are_separate():
    e, d = pair("private-key")
    raw = _raw(_page(d), _page(e), _page(d, e), _page(e, d))
    prefix = raw["messages"][:-1]
    early = cart_request_review.gaps(prefix[:2])
    assert early[0]["state"] == "no_visible_error" and not early[0]["errors"]
    other = cart_request_review.gaps(prefix[:4])
    assert other[0]["state"] == "other_page"
    assert other[0]["errors"] == [{"issued": 2, "turn": 2, "visible_from": 3, "error_line": 1}]
    same = cart_request_review.gaps(prefix[:6])
    assert same[0]["state"] == "same_page_unresolved"
    assert len(same[0]["errors"]) == len(same[0]["completions"]) == 2
    assert "private" not in json.dumps(same)
    assert cart_request_review.gaps(prefix) == []
    assert cart_request_review.gaps(prefix[:2]) == early


def test_unknown_wrapper_is_still_an_error_row():
    e, d = pair("private-key")
    (gap,) = cart_request_review.gaps(_raw(_page({**e, "error": "unknown"}, d))["messages"][:-1])
    assert gap["state"] == "same_page_unresolved"
    assert gap["errors"][0]["error_line"] == 1
    assert "unknown" not in json.dumps(gap)
