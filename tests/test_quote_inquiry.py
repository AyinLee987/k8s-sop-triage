"""Drive inquiry from synthetic visible pages and independent receiver replies."""

from copy import deepcopy

import pytest
from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_cart_rpc_rejection import CART, CONVERT, QUOTE
from test_cart_rpc_review import example
from test_visible_failures import CODE, REQ

from triage import quote_inquiry as inquiry

UN = "Unimplemented"
SHIPPING = "shippingservice"
FAILURE = QUOTE.replace("Unavailable", UN)
REQUEST = "synthetic-quote-17"
ERROR, DONE = example(FAILURE, REQUEST)


def _target(*pages):
    prefix = messages(*pages)
    before = deepcopy(prefix)
    selected = inquiry.target(prefix)
    assert prefix == before
    return selected


@pytest.fixture
def selected():
    result = _target(_page(ERROR, DONE))
    assert result == inquiry.Target(REQUEST, 1, 2)
    return result


def test_select_by_caller_and_status_amid_interleaved_requests():
    other, end = example(CONVERT.replace("Unavailable", UN), "example-4")
    a, b = example(QUOTE, "other-quote")
    selected = _target(_page(other, ERROR, a, end, DONE, b, omitted=31))
    assert selected == inquiry.Target(REQUEST, 2, 5)
    assert REQUEST not in repr(selected)


@pytest.mark.parametrize(
    "reason",
    [QUOTE, CART.replace("Unavailable", UN), CONVERT.replace("Unavailable", UN), QUOTE + ": " + FAILURE],
)
def test_no_lookup_by_fixture_id_position_outer_shipping_wrapper_or_nested_code(reason):
    rows = ["noise"] * 14 + list(example(reason, "example-4")) + ["noise"] * 3
    assert _target(_page(*rows)) is None


@pytest.mark.parametrize(
    "rows",
    [
        (DONE,),
        (DONE, ERROR),
        (ERROR, {**DONE, REQ: "other"}),
        (ERROR, {**DONE, CODE: 503}),
        (ERROR, DONE, {**DONE, CODE: 200}),
        (ERROR, DONE, *example(FAILURE, "second")),
    ],
)
def test_no_reads_for_missing_conflicting_or_ambiguous_witness(rows):
    selected = _target(_page(*rows))
    assert selected is None
    assert inquiry.propose(selected, {}) is None


def test_only_one_initial_successful_exchange():
    assert _target(_page(ERROR), _page(DONE)) is None
    assert _target(_page(ERROR, DONE), _page("more")) is None
    prefix = messages(_page(ERROR, DONE))
    prefix[1]["status"] = "error"
    assert inquiry.target(prefix) is None


def _replies(entry=(None, None, None), returns=(None, None), client=None):
    fields = {
        "entry": {"registered": entry[0], "intercepted": entry[1], "handled": entry[2]},
        "returns": {"method_return": returns[0], "dispatch_return": returns[1]},
        "client": {"inner_client": client},
    }
    fields["all"] = {**fields["entry"], **fields["returns"], **fields["client"]}
    common = {"request": REQUEST, "bound": True, "single": True, "tap": 1, "caller": UN}
    return {name: {**common, "page": name, **values} for name, values in fields.items()}


@pytest.mark.parametrize(
    "entry,returns,client,path,cost,reach,events",
    [
        ((SHIPPING, 1, 1), (UN, UN), UN, "returns", (1, 2), "method", ["method_return"]),
        ((SHIPPING, 1, 1), ("OK", UN), UN, "returns", (1, 2), "method", ["method_to_dispatch"]),
        (("paymentservice", 0, 0), (None, None), UN, "returns entry", (2, 5), "unregistered", []),
        ((SHIPPING, 1, 0), (None, UN), UN, "returns entry", (2, 5), "interceptor_only", ["without_method"]),
        ((SHIPPING, 1, 1), ("OK", "OK"), "OK", "returns client", (2, 3), "method", ["after_inner_client"]),
        ((None, None, None), (None, "OK"), UN, "returns client", (2, 3), "unknown", ["dispatch_to_client"]),
        ((None, 1, 1), (None, "OK"), None, "returns client entry", (3, 6), "method", []),
        ((None, None, None), (None, UN), UN, "returns entry client", (3, 6), "unknown", []),
    ],
)
def test_read_plan_and_observation_cost(selected, entry, returns, client, path, cost, reach, events):
    replies = _replies(entry, returns, client)
    original = deepcopy(replies)
    pages = {}
    for expected in path.split():
        assert inquiry.propose(selected, pages) == expected
        pages[expected] = replies[expected]
    before = deepcopy(pages)
    assert inquiry.propose(selected, pages) is None
    headers = {"request", "page", "bound", "single", "tap", "caller"}
    assert (len(pages), sum(len(reply.keys() - headers) for reply in pages.values())) == cost
    note = inquiry.evidence(selected, pages)
    assert note["reach"] == reach and note["events"] == events
    assert inquiry.located(note) is bool(events or reach == "unregistered")
    full = {"all": replies["all"]}
    assert inquiry.propose(selected, full) is None
    assert (len(full), len(full["all"].keys() - headers)) == (1, 6)
    assert inquiry.evidence(selected, full) == {**note, "registered": entry[0]}
    assert replies == original and pages == before


def test_missing_counter_with_direct_return_and_two_observed_failures(selected):
    replies = _replies((SHIPPING, None, None), (UN, "OK"), "OK")
    first = inquiry.evidence(selected, {"returns": replies["returns"]})
    assert first["reach"] == "method" and first["events"] == ["method_return"]
    # A one-read result may lack a second observed boundary from a later callback.
    full = inquiry.evidence(selected, {"all": replies["all"]})
    assert full["events"] == ["method_return", "after_inner_client"]
    assert inquiry.evidence(selected, {k: replies[k] for k in ("client", "returns", "entry")}) == full


def test_missing_measurements_do_not_prove_a_skipped_call(selected):
    for counts, reach in [((None, None), "unknown"), ((0, None), "unknown"), ((None, 0), "no_method")]:
        pages = {"entry": _replies(("paymentservice", *counts))["entry"]}
        note = inquiry.evidence(selected, pages)
        assert note["reach"] == reach
        assert not inquiry.located(note)
        assert inquiry.propose(selected, pages) == "returns"
    pages = {"entry": _replies(("recommendationservice", 0, 0))["entry"]}
    assert inquiry.located(inquiry.evidence(selected, pages))
    assert inquiry.propose(selected, pages) is None


def _reject(selected, pages):
    before = deepcopy(pages)
    assert inquiry.evidence(selected, pages) is None
    assert inquiry.propose(selected, pages) is None
    assert pages == before


@pytest.mark.parametrize("page", ["entry", "returns", "client", "all"])
@pytest.mark.parametrize(
    "change",
    [
        {"request": "other"},
        {"page": "other"},
        {"caller": "OK"},
        {"bound": False},
        {"single": False},
        {"tap": None},
        {"tap": 0},
        {"tap": 2},
        {"tap": True},
        {"case": "handler"},
    ],
)
def test_each_page_must_match_the_same_single_attempt(selected, page, change):
    replies = _replies()
    pages = {page: {**replies[page], **change}}
    if page != "all":
        later = "entry" if page == "returns" else "returns"
        pages[later] = replies[later]
    _reject(selected, pages)


def test_no_missing_keys_injected_fields_or_mixed_full_and_partial_replies(selected):
    replies = _replies()
    for name, reply in replies.items():
        for key in reply:
            _reject(selected, {name: {k: v for k, v in reply.items() if k != key}})
    _reject(selected, {"returns": {**replies["returns"], "handled": 0}})
    _reject(selected, {"all": replies["all"], "entry": replies["entry"]})


@pytest.mark.parametrize(
    "entry,returns",
    [
        (("paymentservice", None, None), (None, UN)),
        ((SHIPPING, 1, 0), (UN, UN)),
        ((SHIPPING, 0, None), (None, "OK")),
        ((SHIPPING, 0, 1), (None, None)),
        ((SHIPPING, True, 0), (None, None)),
        ((SHIPPING, 1, 2), (None, None)),
    ],
)
def test_receiver_contradictions_in_either_order_and_whole_response(selected, entry, returns):
    replies = _replies(entry, returns)
    for order in [("returns", "entry"), ("entry", "returns"), ("all",)]:
        _reject(selected, {name: replies[name] for name in order})
