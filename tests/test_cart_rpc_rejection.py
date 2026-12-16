"""A displayed 500 may survive these conflicts, but no specific cart RPC may be inferred."""

import json
from copy import deepcopy

import pytest
from test_log_coverage import record
from test_visible_failures import CODE, METHOD, MS, PATH, REQ, STAMP, logs, pair

from triage import cart_rpc_review, trajectory

PRIVATE = "synthetic-private-cart"
RPC = "rpc error: code = Unavailable desc = " + PRIVATE
QUOTE = "failed to get shipping quote: " + RPC
CART = "could not retrieve cart: " + RPC
CONVERT = (
    "failed to get shipping quote: failed to convert currency for shipping cost: " + RPC
)
CALLS = ("shippingservice.GetQuote", "cartservice.GetCart", "currencyservice.Convert")


def _pair(reason=QUOTE):
    error, done = pair(PRIVATE, **{PATH: "/cart"})
    error.update({PATH: "/cart", "error": reason})
    return error, done


def _raw(*pages):
    raw = record(*([page] for page in pages), obj="frontend")
    for call, (args, text) in zip(raw["tool_calls"], pages, strict=True):
        call["result"].update(data=text, params=deepcopy(args))
    return raw


def _reject(raw):
    original = deepcopy(raw)
    view = cart_rpc_review.inspect(raw, trajectory.review(raw))
    assert raw == original
    output = json.dumps(view, ensure_ascii=False, allow_nan=False)
    for value in (*CALLS, PRIVATE, "private-browser", "internal-call-", STAMP):
        assert value not in output


@pytest.mark.parametrize(
    "damage", ["different_error", "missing_body", "other_pod", "wrong_status"]
)
def test_archive_must_confirm_the_same_visible_reply(damage):
    raw = _raw(logs(*_pair()))
    result = raw["tool_calls"][0]["result"]
    if damage == "different_error":
        result["data"] = logs(*_pair(CONVERT))[1]
    elif damage == "missing_body":
        del result["data"]
    elif damage == "other_pod":
        result["params"]["pod_name"] = "frontend-another"
    else:
        result["status"] = "no_data"
    _reject(raw)


@pytest.mark.parametrize(
    "change", [{"error": PRIVATE}, {"return_code": 1}, {"status": "error"}]
)
def test_message_failure_overrides_a_plausible_pair_and_successful_archive(change):
    raw = _raw(logs(*_pair(CART)))
    raw["messages"][1].update(change)
    _reject(raw)


@pytest.mark.parametrize("parallel", [False, True])
def test_two_pages_cannot_supply_one_pair_even_with_identical_request_identity(
    parallel,
):
    error, done = _pair(CONVERT)
    raw = _raw(logs(error), logs(done))
    if parallel:
        first, a, second, b, final = raw["messages"]
        first["tool_calls"].extend(second["tool_calls"])
        raw["messages"] = [first, b, a, final]
    _reject(raw)


@pytest.mark.parametrize(
    "conflict", ["status", "reason", "duration_type", "pod", "duplicate_keys"]
)
def test_a_later_page_can_veto_a_previously_complete_pair(conflict):
    error, done = _pair()
    other = {
        "status": logs({**done, CODE: 200}),
        "reason": logs({**error, "error": CART}),
        "duration_type": logs({**done, MS: float(done[MS])}),
        "pod": logs(done, pod_name="frontend-other"),
        # Both interpretations must be vetoed even if the last ID is unrelated.
        "duplicate_keys": logs(json.dumps(done)[:-1] + ', "http.req.id":"other"}'),
    }[conflict]
    raw = _raw(logs(error, done), other)
    raw["tool_calls"].reverse()
    _reject(raw)


def test_same_page_ambiguous_error_or_second_incompatible_completion_withdraws_the_pair():
    error, done = _pair()
    duplicate = '{"error":"unrelated",' + json.dumps(error)[1:]
    _reject(_raw(logs(duplicate, done)))
    _reject(_raw(logs(error, done, {**done, "session": "different"})))


def test_contradiction_still_visible_when_its_archive_is_missing():
    error, done = _pair()
    raw = _raw(logs(error, done), logs({**done, CODE: 200}))
    del raw["tool_calls"][1]["result"]["data"]
    _reject(raw)


def test_error_displayed_after_completion_cannot_locate_a_call():
    error, done = _pair()
    _reject(_raw(logs(done, error)))


@pytest.mark.parametrize(
    "change",
    [
        {REQ: "another-request"},
        {"session": "another-browser"},
        {METHOD: "POST"},
        {PATH: "/cart/checkout"},
        {CODE: 503},
        {"severity": "warning"},
        {"level": "info"},
        {"timestamp": STAMP + "042000001Z"},  # One nanosecond after completion.
        {
            "timestamp": STAMP + "029Z"
        },  # Exactly 13 ms before a 12 ms truncated duration.
    ],
)
def test_error_must_match_the_completed_request_and_fit_its_lifetime(change):
    error, done = _pair()
    _reject(_raw(logs({**error, **change}, done)))


@pytest.mark.parametrize(
    "method,path,status",
    [
        ("POST", "/cart", 500),
        ("GET", "/", 500),
        ("POST", "/cart/checkout", 500),
        ("GET", "/cart", 503),
    ],
)
def test_a_genuine_error_on_a_different_route_or_status_is_not_a_cart_rpc(
    method, path, status
):
    error, done = _pair()
    route = {METHOD: method, PATH: path}
    _reject(_raw(logs({**error, **route}, {**done, **route, CODE: status})))


@pytest.mark.parametrize("wrong_id", [False, True])
def test_filter_echo_cannot_supply_a_reason_and_a_wrong_inner_id_cannot_authorize_one(
    wrong_id,
):
    error, done = _pair(QUOTE if wrong_id else "different failure")
    args, text = logs(error, done, filter=QUOTE)
    raw = _raw((args, text))
    msg = raw["messages"][1]
    meta = {
        "tool_name": "fetch_pod_logs",
        "tool_call_id": "other" if wrong_id else msg["tool_call_id"],
    }
    msg["content"] = (
        f"Params used for the tool call: {json.dumps(args)}. The tool call output follows on the next line.\n"
        f"tool_call_metadata={json.dumps(meta)}\n{text}"
    )
    _reject(raw)
