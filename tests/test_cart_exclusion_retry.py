"""Constrain a one-term preview to usable replies and enough room for every old row."""

import json
import re
from copy import deepcopy

import pytest
from test_cart_exclusion import example
from test_cart_reply_guards import _raw
from test_cart_rpc_rejection import CART, _pair
from test_log_funnel import STAMP, page

from scripts import cart_exclusion_review
from triage import cart_exclusion_retry as retry

_INCLUDE = "request complete|rpc error"
_START = "2026-01-02T14:00:00Z"
_END = "2026-01-02T14:02:00Z"


def close_window(args, text, start=_START, end=_END, clock="2026-01-02T14:03:00Z"):
    header = f"- Log time range: {start} (UTC) to {end} (UTC)"
    before = "- Log time range: None (fetching logs available via \u0060kubectl logs\u0060)"
    assert before in text
    return {**args, "start_time": start, "end_time": end}, text.replace(before, header).replace(STAMP, clock)


def sample(limit=3, exclude="health|PiNg", include=_INCLUDE, removed=2, available=1, earlier=0, closed=True):
    _, done = _pair(CART)
    matched = available + removed + earlier
    args, text = page(
        total=matched,
        matched=matched,
        excluded=removed,
        available=available,
        include=include,
        exclude=exclude,
        limit=limit,
        window=False,
    )
    n = min(available, limit or available)
    footer = text.split("\n", n)[-1]
    text = "\n".join([*(json.dumps({**done, "http.req.id": f"synthetic-{i}"}) for i in range(n)), footer])
    return close_window(args, text) if closed else (args, text.replace(STAMP, "2026-01-02T14:03:00Z"))


def test_only_one_branch_and_one_argument_change_in_memory():
    args, text = sample()
    original = deepcopy(args)
    decision = retry.plan(args, text)
    assert decision == {
        "action": "preview",
        "reason": "word_boundary",
        "upper": 3,
        "shown": 1,
        "available": 1,
        "excluded": 2,
        "unpaired": 1,
        "limit": 3,
    }
    candidate = retry._candidate(args, text)
    assert candidate == {**args, "exclude_filter": r"health|\bPiNg\b"}
    assert candidate is not args and args == original
    assert retry.plan(candidate, text) is None
    for value in ("health", "PiNg", args["pod_name"], args["filter"], "synthetic", "private"):
        assert value not in json.dumps(decision)


@pytest.mark.parametrize(
    "row,excluded",
    [
        ("failed to get shipping quote", False),
        ("shippingservice", False),
        ("SHOPPING", False),
        ("GET /PING", True),
        ("ping", True),
        ("a-ping-1", True),
        ("pinging", False),
        ("unhealthy", True),
        ("shipping quote: ping failed", True),
        ("x_ping", False),
    ],
)
def test_synthetic_literal_boundary_is_narrower_but_can_still_drop_real_messages(row, excluded):
    # Only the hard-coded synthetic test expression may be compiled here.
    args, text = sample()
    assert retry._candidate(args, text)["exclude_filter"] == r"health|\bPiNg\b"
    assert re.search("health|PiNg", row, re.IGNORECASE)
    assert bool(re.search(r"health|\bPiNg\b", row, re.IGNORECASE)) == excluded


@pytest.mark.parametrize(
    "include",
    [None, "", "request complete|request error", 'http.resp.status": [0-9]|level:(err|warn)|rpc error'],
)
def test_supported_include_and_closed_window(include):
    args, body = sample(include=include)
    assert retry.plan(args, body)["action"] == "preview"


@pytest.mark.parametrize(
    "changes,reason",
    [
        ({"limit": 2}, "display"),
        ({"limit": None}, "display"),
        ({"available": 4, "limit": 2}, "display"),
        ({"closed": False}, "window"),
        ({"include": "request complete"}, "include"),
        ({"include": "request complete|rpc.*error"}, "include"),
        ({"include": "request complete|convert"}, "include"),
        ({"exclude": "ping|shipping"}, "other_exclusion"),
        ({"exclude": "ping|quote"}, "other_exclusion"),
        ({"exclude": "ping|PING"}, "other_exclusion"),
        ({"exclude": "x" * 1019 + "|ping"}, "other_exclusion"),
    ],
)
def test_no_new_query_for_an_unverified_change(changes, reason):
    args, text = sample(**changes)
    result = retry.plan(args, text)
    assert result["action"] == "review" and result["reason"] == reason
    assert retry._candidate(args, text) is None


def test_use_available_plus_excluded_not_matched_before_window():
    args, text = sample(earlier=80)
    check = retry.plan(args, text)
    assert check["action"] == "preview" and check["upper"] == 3


@pytest.mark.parametrize(
    "changes", [{"removed": 0}, {"exclude": "quote"}, {"exclude": "p.ng"}, {"exclude": "health"}]
)
def test_no_proposal_without_a_ping_overlap_and_an_actual_removal(changes):
    args, text = sample(**changes)
    assert retry.plan(args, text) is None
    assert retry._candidate(args, text) is None


def test_missing_gap_or_unverified_footer_produces_no_retry():
    assert retry.plan(*example(*_pair(CART))) is None
    args, text = sample()
    assert retry.plan(args, text.replace("Excluded: 2", "Excluded: 4")) is None
    assert retry.plan({}, None) is None


def test_no_implicit_review_entry_and_no_use_of_a_conflicting_archive():
    raw = _raw(sample())
    _, (base,) = cart_exclusion_review.audit(raw)
    _, (full,) = cart_exclusion_review.audit(raw, include_retry=True)
    assert full.pop("retry") == retry.plan(*sample())
    assert full == base and "retry" not in base
    raw["tool_calls"][0]["result"]["data"] = "unknown"
    _, (damaged,) = cart_exclusion_review.audit(raw, include_retry=True)
    assert "retry" not in damaged and "reply" not in damaged
