"""A draft review is allowed only the closed prefix and verified visible source pages."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_cart_rpc_rejection import CART, CONVERT, PRIVATE, QUOTE
from test_cart_rpc_review import example
from test_visible_failures import CODE, MS, STAMP

from triage import cart_burst


def _pair(i, ms, reason=QUOTE):
    err, done = example(reason, f"private-burst-{i}")
    return ({**err, "timestamp": STAMP + f"{ms - 1:03d}Z"}, {**done, "timestamp": STAMP + f"{ms:03d}Z"})


def _group(*milliseconds, start=0):
    return [r for i, t in enumerate(milliseconds, start) for r in _pair(i, t)]


def _bursts(*pages):
    prefix = messages(*pages)
    before = deepcopy(prefix)
    view = cart_burst.review(prefix)
    assert prefix == before
    assert all(
        s not in json.dumps(view)
        for s in (PRIVATE, STAMP, "private-burst", "private-browser", "frontend-", "http.req.id")
    )
    return view["bursts"]


@pytest.mark.parametrize(
    "times,counts",
    [
        ((4, 4, 4), [3]),
        ((14, 15), []),
        ((14, 15, 16), [3]),
        ((14, 15, 17), []),
        ((16, 14, 15, 19, 19, 21), [3, 3]),
        ((14, 15, 16, 17), []),
        ((14, 16, 18, 20, 22), []),
        ((14, 15, 16, 20, 21), [3]),
        ((14, 15, 16, 19, 20, 21, 22), [3]),
    ],
)
def test_only_distinct_isolated_sets_and_no_chaining(times, counts):
    result = _bursts(_page(*_group(*times), omitted=8))
    assert [s["count"] for s in result] == counts
    for b in result:
        assert b["omitted"] == 8 and b["shown"] == 2 * len(times)
        assert b["issued"] == b["turn"] == 1 and b["visible_from"] == 2
        assert b["span_ms"] <= 2
        (site,) = b["groups"]
        assert site["rpc"] == "shippingservice.GetQuote" and site["count"] == b["count"]


@pytest.mark.parametrize("ns,counts", [(1999999, [3]), (2000000, [3]), (2000001, [])])
def test_nanosecond_boundary(ns, counts):
    rows = _group(10, 10, 12)
    rows[-1]["timestamp"] = STAMP + f"{10000000 + ns:09d}Z"
    assert [s["count"] for s in _bursts(_page(*rows))] == counts


def test_quote_outside_is_not_a_member_even_with_identical_status():
    outside = _pair(0, 31)
    a, b, c = _pair(1, 11, CART), _pair(2, 12, CONVERT), _pair(3, 13)
    (batch,) = _bursts(_page(*outside, *a, *b, c[1], *b))
    assert batch["count"] == 3
    assert [row.get("rpc") for row in batch["groups"]] == [
        "cartservice.GetCart",
        "currencyservice.Convert",
        None,
    ]
    assert [row["completion_line"] for row in batch["groups"]] == [4, 6, 7]


@pytest.mark.parametrize("reverse", [True, False])
def test_choose_first_complete_membership_never_borrow_a_later_error(reverse):
    rows = _group(20, 21, 22)
    pages = [_page(*rows[1::2]), _page(*rows)]
    if reverse:
        pages.reverse()
    (batch,) = _bursts(*pages)
    assert batch["issued"] == 1
    assert batch["groups"][0]["state"] == ("caller" if reverse else "unpaired")


@pytest.mark.parametrize("overlap", ["split", "contained", "partial", "chain"])
def test_never_stitch_or_select_between_overlapping_groups(overlap):
    rows = _group(20, 21, 22, 22)
    first, second = {
        "split": (rows[:4], rows[4:]),
        "contained": (rows[:6], rows),
        "partial": (rows[:6], rows[2:]),
        "chain": (rows[:6], [*rows, *_pair(5, 23)]),
    }[overlap]
    assert not _bursts(_page(*first), _page(*second))


@pytest.mark.parametrize("damage", ["success", "identity", "duplicate", "duration", "timestamp"])
def test_later_conflicting_source_does_not_shrink_a_burst_to_match(damage):
    rows = _group(20, 21, 22, 22)
    last = rows[-1]
    extra = {
        "success": {**last, CODE: 200},
        "identity": {**last, "session": "second"},
        "duplicate": json.dumps(last)[:-1] + ', "http.req.id":"extra"}',
        "duration": {**last, MS: False},
        "timestamp": {**last, "timestamp": "invalid"},
    }[damage]
    msgs = messages(_page(*rows), _page(extra))
    assert cart_burst.review(msgs[:2])["bursts"][0]["count"] == 4
    assert cart_burst.review(msgs) is None
    assert cart_burst.review(msgs[:2])["bursts"][0]["count"] == 4


@pytest.mark.parametrize(
    "damage", ["partial", "pending", "approval", "duplicate", "wrong_tool", "wrong_id", "terminal"]
)
def test_require_complete_dispatch_before_a_final_answer(damage):
    first, a, second, b = messages(_page(*_group(20, 21, 22)), _page(*_group(30, 31, 32, start=5)))
    if damage == "partial":
        prefix = [first, a, second]
    elif damage == "pending":
        prefix = [first, second, b]
    else:
        prefix = [first, a, second, b]
        if damage == "approval":
            first["pending_approval"] = False
        if damage == "duplicate":
            prefix.append(b)
        if damage == "wrong_tool":
            b["name"] = "other"
        if damage == "wrong_id":
            a["tool_call_id"] = "missing"
        if damage == "terminal":
            prefix.append({"role": "assistant", "content": "answer"})
    assert cart_burst.review(prefix) is None


def test_parallel_replies_keep_issue_coordinates_even_if_arrival_reversed():
    a, b, c, d = messages(_page(*_group(20, 21, 22)), _page(*_group(30, 31, 32, start=5)))
    a["tool_calls"].extend(c["tool_calls"])
    assert cart_burst.review([a, d, b]) == cart_burst.review([a, b, d])
    bursts = cart_burst.review([a, d, b])["bursts"]
    assert [r["issued"] for r in bursts] == [1, 2] and all(r["visible_from"] == 2 for r in bursts)
