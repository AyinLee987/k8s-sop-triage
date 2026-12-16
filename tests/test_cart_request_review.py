"""Cart tool-page identities are local to an investigation."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page, _raw
from test_cart_rpc_rejection import CART, CONVERT, PRIVATE, QUOTE
from test_cart_rpc_review import example
from test_visible_failures import CODE, REQ, STAMP

from triage import cart_request_review as index


def messages(*pages):
    return _raw(*pages)["messages"][:-1]


def test_same_status_and_same_rpc_still_have_distinct_request_references():
    a = example(QUOTE, "private-a")
    b = example(QUOTE, "private-b")
    c = example(CONVERT, "private-c")
    d = example(CART, "private-d")
    success = {**b[1], REQ: "private-ok", CODE: 200}
    prefix = messages(_page(*a, *b, *a, *c, *d, success, omitted=5), _page(*b, success))
    before = deepcopy(prefix)
    result = index.review(prefix)
    assert before == prefix
    assert (result["verified_frontend_pages"], result["omitted_pages"]) == (2, 1)
    assert result["page_request_pairs"] == 7 and result["distinct_requests"] == 5
    assert result["repeated_on_other_pages"] == 2
    assert result["outcomes"] == {
        "shippingservice.GetQuote": 2,
        "currencyservice.Convert": 1,
        "cartservice.GetCart": 1,
        "http_200": 1,
    }
    refs = result["requests"][1]["references"]
    assert [(r["visible_from"], r["issued"], r["error_line"], r["completion_line"]) for r in refs] == [
        (2, 1, 3, 4),
        (3, 2, 1, 2),
    ]
    output = json.dumps(result)
    for value in (PRIVATE, "private-", "tool_call_id", "rpc error:", STAMP, "pod_name", "attempts"):
        assert value not in output


def test_no_cross_page_join_and_no_backdating_a_later_complete_pair():
    e, d = example(QUOTE, "private-key")
    prefix = messages(_page(d), _page(e), _page(*[d, e]), _page(e, d))
    early = index.review(prefix[:6])
    assert early["outcomes"] == {"unresolved_500": 1}
    late = index.review(prefix)
    assert late["outcomes"] == {"shippingservice.GetQuote": 1}
    refs = late["requests"][0]["references"]
    assert [r["issued"] for r in refs] == [1, 3, 4]
    assert [r["visible_from"] for r in refs if "rpc" in r] == [5]
    assert index.review(prefix[:6]) == early


@pytest.mark.parametrize(
    "field,value",
    [(CODE, 200), (CODE, 500.0), ("session", "another"), ("http.req.path", "/"), ("http.resp.took_ms", 1)],
)
def test_later_contradiction_only_withdraws_the_current_match(field, value):
    e, d = example(QUOTE, "key")
    prefix = messages(_page(e, d), _page({**d, field: value}))
    assert index.review(prefix[:2])["distinct_requests"] == 1
    assert index.review(prefix)["requests"] == []


def test_error_and_success_are_never_merged_or_counted_as_recovery():
    e, d = example(QUOTE, "key")
    assert not index.review(messages(_page({**d, CODE: 200}), _page(e)))["requests"]
    assert not index.review(messages(_page(e), _page({**d, CODE: 200})))["requests"]


def test_conflicting_duplicate_keys_cannot_add_or_amend_a_request():
    e, d = example(QUOTE, "key")
    duplicate = json.dumps(d)[:-1] + ', "http.req.id":"second"}'
    assert not index.review(messages(_page(e, d), _page(duplicate)))["requests"]


def test_late_reply_keeps_original_issue_turn_and_later_visibility():
    a, b = example(QUOTE, "key")
    x, y, u, v = messages(_page(a, b), _page(b))
    view = index.review([x, u, v, {"role": "assistant", "content": "waiting"}, y])
    refs = view["requests"][0]["references"]
    assert [(r["issued"], r["turn"], r["visible_from"]) for r in refs] == [(2, 2, 3), (1, 1, 4)]


@pytest.mark.parametrize(
    "damage", ["args", "tool", "data", "envelope", "status", "container", "filter", "duplicate_reply"]
)
def test_only_unambiguous_successful_scoped_replies(damage):
    a, b = example(QUOTE, "key")
    x, y = messages(_page(a, b))
    if damage == "duplicate_reply":
        assert index.review([x, y, y]) is None
        return
    if damage == "args":
        x["tool_calls"][0]["arguments"] = "{}"
    if damage == "tool":
        y["name"] = "other"
    if damage == "data":
        y["data"] = "private"
    if damage == "envelope":
        y["content"] = y["content"].split("\n", 1)[-1]
    if damage == "status":
        y["return_code"] = 1
    if damage == "container":
        y["content"] = y["content"].replace("request complete", 'request complete", "container":"other')
    if damage == "filter":
        y["content"] = y["content"].replace("Showing all 2", "Showing all 4")
    assert not index.review([x, y])["verified_frontend_pages"]
