"""Check the exact old lines, without executing patterns from any history."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_cart_gap_coach import COMPLETE, PATH, STATUS, VERB, prefix
from test_cart_reply_guards import _page
from test_cart_rpc_rejection import _pair
from test_visible_failures import REQ

from scripts import cart_filter_witnesses as audit

_START = "2026-01-02T14:00:00Z"
_END = "2026-01-02T14:01:30Z"


def _page_at(*rows, spaces=False):
    args, text = _page(
        *(
            json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ": " if spaces else ":"))
            for row in rows
        )
    )
    args.update(start_time=_START, end_time=_END)
    return args, text.replace(
        "None (fetching logs available via `kubectl logs`)", f"{_START} (UTC) to {_END} (UTC)"
    )


def _selection(*pages, pattern=STATUS, **changes):
    h = prefix(*pages)
    pending = deepcopy(h[0])
    req = pending["tool_calls"][0]
    req["id"] = "new"
    req["function"]["arguments"] = json.dumps({**pages[0][0], "filter": pattern, **changes})
    return [*h, pending]


@pytest.mark.parametrize(
    "pattern",
    [
        STATUS,
        STATUS.replace(".", r"\."),
        COMPLETE.upper(),
        PATH + ".*" + COMPLETE,
        VERB + PATH + ".*" + STATUS,
        STATUS + ".*" + COMPLETE,
    ],
)
def test_compare_prior_rows_before_new_receipt(pattern):
    h = _selection(_page_at(*_pair()), pattern=pattern)
    before = deepcopy(h)
    [item] = audit.measure(h)
    assert before == h
    assert item == {
        "issued": 2,
        "turn": 2,
        "example": {
            "scope": "same",
            "prior": {"issued": 1, "turn": 1, "visible_from": 2, "error_line": 1, "completion_line": 2},
        },
    }
    out = json.dumps(item)
    for secret in ("private", "frontend", "Unavailable", "tool_call", "2026", "request error", pattern):
        assert secret not in out


@pytest.mark.parametrize(
    "pattern",
    [
        r"(?i)danger",
        STATUS + r"\.*" + COMPLETE,
        STATUS + "|request error",
        r"(.+)+",
        None,
        STATUS + " ",
        COMPLETE + ".*" + COMPLETE,
    ],
)
def test_unknown_conditions_are_not_executed(pattern):
    assert not audit.measure(_selection(_page_at(*_pair()), pattern=pattern))


@pytest.mark.parametrize("extra", ["http.resp.status", "httpXrespYſtatus", "http_resp_status"])
def test_an_error_can_still_match_the_broader_field_pattern(extra):
    err, done = _pair()
    err[extra] = 500
    for pattern in (STATUS, STATUS.replace(".", r"\.")):
        assert not audit.measure(_selection(_page_at(err, done), pattern=pattern))[0]["example"]


def test_compare_actual_text_before_choosing_the_first_usable_page():
    pair = _pair()
    a = _page_at(*pair, spaces=True)
    b = _page_at(*pair)
    [item] = audit.measure(_selection(a, b, b))
    assert item["example"]["prior"]["issued"] == 2
    assert not audit.measure(_selection(a))[0]["example"]
    assert not audit.measure(_selection(b, pattern=COMPLETE + ".*" + STATUS))[0]["example"]


@pytest.mark.parametrize(
    "damage",
    ["no_id", "other_request", "reversed", "cross_page", "contradiction", "unseen", "corrupt", "mixed"],
)
def test_incomplete_or_contradictory_evidence_does_not_supply_a_pair(damage):
    e, d = _pair()
    if damage == "no_id":
        del e[REQ]
    if damage == "other_request":
        e[REQ] = "other"
    pages = [_page_at(e, d)]
    if damage == "reversed":
        pages = [_page_at(d, e)]
    if damage == "cross_page":
        pages = [_page_at(e), _page_at(d)]
    if damage == "contradiction":
        pages.append(_page_at({**d, "session": "somebody-else"}))
    if damage == "mixed":
        e["container"] = "sidecar"
        pages = [_page_at(e, d)]
    h = _selection(*pages)
    if damage == "unseen":
        h = h[-1:]
    if damage == "corrupt":
        h[1]["content"] = h[1]["content"].replace("Display: Showing all 2", "Display: Showing all 3")
    assert not audit.measure(h)[0]["example"]


def test_same_batch_never_supplies_a_pair_and_reply_order_does_not_change_positions():
    same = _page_at(*_pair())
    h = _selection(same, same)
    batch = {"role": "assistant", "tool_calls": h[0]["tool_calls"] + h[2]["tool_calls"]}
    one = audit.measure([batch, h[1], h[3], h[4]])
    assert one == audit.measure([batch, h[3], h[1], h[4]])
    assert one[0]["example"]["prior"]["issued"] == 1
    assert not audit.measure(
        [{"role": "assistant", "tool_calls": batch["tool_calls"] + h[-1]["tool_calls"]}]
    )[0]["example"]


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        ({"start_time": "-60", "end_time": None}, "other_window"),
        ({"pod_name": "frontend-elsewhere"}, "other_pod"),
        ({"end_time": "2026-01-02T14:01:31Z"}, "other_window"),
    ],
)
def test_unrelated_selections_are_separately_counted(changed, expected):
    [item] = audit.measure(_selection(_page_at(*_pair()), **changed))
    assert item["example"]["scope"] == expected
    counts = audit._summarize({2: item}, [2, 5])
    assert counts["after_" + expected] == 1 and counts["after_unsupported"] == 1 and counts["same"] == 0
