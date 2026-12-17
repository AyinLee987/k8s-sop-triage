"""Synthetic frontend records only. Distinguish an HTTP failure from its proposed RPC cause."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page, _raw
from test_cart_rpc_rejection import CART, CONVERT, QUOTE
from test_cart_rpc_rejection import _raw as archived
from test_cart_rpc_review import example
from test_cart_source_conflict import config, pair, start
from test_visible_failures import STAMP, logs

from triage import (
    cart_feedback,
    cart_request_review,
    cart_rpc_review,
    quote_coach,
    trajectory,
    visible_failures,
)


@pytest.mark.parametrize("reason", [CART, QUOTE, CONVERT])
@pytest.mark.parametrize("offset", ["041000001", "043"])
def test_start_after_error_withholds_rpc_but_keeps_the_http_failure(reason, offset):
    err, done = example(reason.replace("Unavailable", "Unimplemented"), "private-request")
    page = _page(start(done, timestamp=STAMP + offset + "Z"), err, done)
    prefix = _raw(page)["messages"][:-1]
    before = deepcopy(prefix)
    assert cart_rpc_review.reply(*page)["groups"] == [{"state": "unpaired", "count": 1, "completion_line": 3}]
    assert cart_feedback.suggest(page[0], prefix[-1], retry=True)[0] == "unpaired"
    assert cart_request_review.review(prefix)["outcomes"] == {"unresolved_500": 1}
    (gap,) = cart_request_review.gaps(prefix)
    assert gap["state"] == "same_page_unresolved"
    assert gap["errors"][0]["error_line"] == 2
    assert not quote_coach.advise(prefix)
    assert prefix == before


@pytest.mark.parametrize("first", [True, False])
def test_separate_start_page_can_veto_only_the_same_request_at_the_current_cutoff(first):
    a, b = pair("private-a"), pair("private-b")
    event = start(a[1], timestamp="2026-01-02T22:01:00.041000001+08:00")
    pages = [_page(*a, *b), _page(event)]
    if first:
        pages.reverse()
    prefix = _raw(*pages)["messages"][:-1]
    early = cart_request_review.review(prefix[:2])
    assert early["outcomes"] == ({} if first else {"shippingservice.GetQuote": 2})
    view = cart_request_review.review(prefix)
    assert view["outcomes"] == {"shippingservice.GetQuote": 1, "unresolved_500": 1}
    (proof,) = quote_coach.advise(config(prefix))["caller"]
    assert proof["issued"] == (2 if first else 1)
    assert (proof["error_line"], proof["completion_line"]) == (3, 4)
    assert "private" not in json.dumps(view)
    assert early == cart_request_review.review(prefix[:2])


@pytest.mark.parametrize("same_page", [True, False])
def test_archive_and_visible_witnesses_do_not_turn_a_clock_conflict_into_clean_logs(same_page):
    err, done = pair("private-key")
    event = start(done, timestamp=STAMP + "042Z")
    pages = [logs(err, done, event)] if same_page else [logs(err, done), logs(event)]
    raw = archived(*pages)
    raw["tool_calls"].reverse()
    trace = trajectory.review(raw)
    (fact,) = visible_failures.page_facts(raw, trace)
    assert fact["http_500"] == 1 and fact["paired_errors"] == 0
    assert visible_failures.counterexample(fact, "http_500")["completion_line"] == 2
    assert not visible_failures.counterexample(fact, "paired_errors")
    assert cart_rpc_review.inspect(raw, trace)["pages"][0]["groups"] == [
        {"state": "unpaired", "count": 1, "completion_line": 2}
    ]


@pytest.mark.parametrize(
    "stamp",
    [
        {},
        {"timestamp": STAMP + "041Z"},
        {"timestamp": "2026-01-02T22:01:00.041000000+08:00"},
        {"timestamp": "2026-01-02T22:01:00.040999999+08:00"},
        {"timestamp": "2026-01-02T22:01:00.041"},
    ],
)
@pytest.mark.parametrize("layout", ["before", "between", "after", "separate", "duplicate"])
def test_merged_page_order_or_an_incomparable_start_alone_cannot_veto_a_pair(stamp, layout):
    err, done = pair("one")
    event = start(done, **stamp)
    pages = {
        "before": [_page(event, err, done)],
        "between": [_page(err, event, done)],
        "after": [_page(err, done, event)],
        "separate": [_page(err, done), _page(event)],
        "duplicate": [_page(event, err, done), _page(event, err, done)],
    }[layout]
    prefix = _raw(*pages)["messages"][:-1]
    assert cart_request_review.review(prefix)["outcomes"] == {"shippingservice.GetQuote": 1}
    assert quote_coach.advise(config(prefix))["caller"][0]["issued"] == 1
