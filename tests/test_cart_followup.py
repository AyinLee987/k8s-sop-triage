"""Synthetic visible pages only. All time comparisons use a single frontend clock."""

import json
from copy import deepcopy

import pytest
from test_log_coverage import PRIVATE, page, record

from triage.cart_followup import inspect
from triage.trajectory import review

POD = "frontend-private-pod"
MS = 1_000_000
SECOND = 1000 * MS


def event(
    ns,
    message="request complete",
    *,
    key="private-order",
    user="private-shopper",
    status=200,
    ms=8,
    cart=False,
):
    seconds, nanos = divmod(ns + SECOND, SECOND)
    row = {
        "timestamp": f"2026-03-01T08:09:{seconds:02d}.{nanos:09d}Z",
        "message": message,
        "http.req.id": key,
        "http.req.method": "GET" if cart else "POST",
        "http.req.path": "/cart" if cart else "/cart/checkout",
        "session": user,
    }
    if message == "request complete":
        row.update({"http.resp.status": status, "http.resp.took_ms": ms})
    return row


def failed(ns=0, key="private-cart", **args):
    return event(ns, cart=True, key=key, status=500, **args)


def logs(*rows, pod=POD, **params):
    return page(
        *(r if isinstance(r, str) else json.dumps(r) for r in rows),
        pod_name=pod,
        **params,
    )


def result(*pages):
    raw = record(list(pages))
    return inspect(raw, review(raw))


def test_order_page_seen_first_and_time_only_decoys_do_not_change_identity():
    order = logs(
        event(1_700_000, "placing order"),
        event(7 * MS, "order placed"),
        event(9_900_000),
        omitted=40,
    )
    carts = logs(
        failed(300, "other", user="other"),
        failed(),
        failed(100, "decoy", user="decoy"),
    )
    raw = record([order], [carts], [carts, order])
    trace = review(raw)
    snapshot = deepcopy((raw, trace))
    view = inspect(raw, trace)
    assert (raw, trace) == snapshot
    assert view["cart_failures"] == view["duplicate_cart_lines"] == view["cart_sessions"] == 3
    assert view["different_session_pairs"] == 2
    assert view["direct"] == 1 and view["inferred"] == view["ambiguous_pairs"] == 0
    assert view["pairs"] == [
        {
            "cart": {"call": 2, "line": 2, "visible_from": 3},
            "checkout": {"call": 1, "line": 3, "visible_from": 2},
            "cart_status": 500,
            "status": 200,
            "basis": "placing",
            "visible_from": 3,
            "gap_ns": 1_700_000,
            "start_bounds_ns": [900_000, 1_700_000],
            "complete_gap_ns": 9_900_000,
            "placing": {"call": 1, "line": 1, "visible_from": 2},
            "placing_gap_ns": 1_700_000,
            "placed": {"call": 1, "line": 2, "visible_from": 2},
            "placed_gap_ns": 7 * MS,
        }
    ]
    for private in ("private", "decoy", "internal-call", "2026-", "08:09", PRIVATE):
        assert private not in json.dumps(view)


def test_failed_submission_still_has_a_direct_start_and_its_own_outcome():
    events = [
        failed(),
        event(123, "request started"),
        event(124, "placing order"),
        event(8 * MS, "request error"),
        event(8 * MS + 124, status=500),
    ]
    note = result(logs(*reversed(events)))
    (pair,) = note["pairs"]
    assert pair["basis"] == "started" and pair["started"]["line"] == 4
    assert pair["start_bounds_ns"] == [123, 123]
    assert pair["status"] == 500 and pair["gap_ns"] == 123
    assert "placed" not in pair


@pytest.mark.parametrize(
    "delta, accepted",
    [(-1, False), (0, False), (1, True), (SECOND, True), (SECOND + 1, False)],
)
def test_direct_boundaries_depend_on_the_start_not_the_completion(delta, accepted):
    note = result(logs(failed(), event(delta, "request started"), event(delta + 8 * MS)))
    assert note["direct"] == int(accepted)
    assert bool(note["pairs"]) == accepted


@pytest.mark.parametrize(
    "upper, accepted, ambiguous",
    [
        (0, False, False),
        (MS - 1, False, True),
        (MS, True, False),
        (SECOND, True, False),
        (SECOND + 1, False, True),
        (SECOND + MS, False, False),
    ],
)
def test_completion_only_requires_the_whole_truncation_interval(upper, accepted, ambiguous):
    note = result(logs(failed(), event(upper + 8 * MS)))
    assert note["direct"] == 0
    assert note["inferred"] == int(accepted)
    assert note["ambiguous_pairs"] == int(ambiguous)
    if accepted:
        (pair,) = note["pairs"]
        assert pair["basis"] == "inferred" and pair["gap_ns"] is None
        assert pair["start_bounds_ns"] == [upper - MS, upper]


@pytest.mark.parametrize(
    "extra",
    [
        failed(1, "second-cart"),
        event(9 * MS, key="second-order"),
        event(8 * MS + 1, key="boundary-order"),
        event(MS, "placing order", key="missing-end"),
        event(MS, "request started", key="missing-end"),
    ],
)
def test_no_greedy_match_even_if_one_of_two_candidates_is_uncertain(extra):
    note = result(logs(failed(), event(10 * MS), extra))
    assert note["ambiguous_pairs"] == 2 and not note["pairs"]


def test_independent_episodes_in_one_session_do_not_veto_each_other():
    note = result(
        logs(
            failed(),
            event(10 * MS),
            failed(2 * SECOND, "second-cart"),
            event(2 * SECOND + 10 * MS, key="second-order"),
        )
    )
    assert note["cart_sessions"] == 1 and note["inferred"] == 2
    assert not note["ambiguous_pairs"]


@pytest.mark.parametrize("cart", [False, True])
def test_a_conflicted_competitor_cannot_create_a_unique_match(cart):
    if cart:
        competitor = failed(1, "other")
        contradiction = {**competitor, "http.resp.status": 200}
    else:
        competitor = event(10 * MS, key="other")
        contradiction = {**competitor, "session": "another"}
    for first, second in ((competitor, contradiction), (contradiction, competitor)):
        note = result(logs(failed(), event(10 * MS), first), logs(second))
        assert note["ambiguous_pairs"] == 2 and not note["pairs"]


@pytest.mark.parametrize("elapsed", [8 * MS - 1, 8 * MS, 9 * MS - 1, 9 * MS])
def test_logged_duration_requires_the_same_integer_millisecond_bin(elapsed):
    note = result(logs(failed(), event(1, "request started"), event(1 + elapsed)))
    assert note["direct"] == int(8 * MS <= elapsed < 9 * MS)


def test_same_session_different_pod_and_same_pod_different_session():
    note = result(logs(failed()), logs(event(10 * MS), pod="frontend-second-pod"))
    assert not note["pairs"] and not note["different_session_pairs"]
    note = result(logs(failed(), event(10 * MS, user="other")))
    assert not note["pairs"] and note["different_session_pairs"] == 1


@pytest.mark.parametrize(
    "change",
    [
        {"http.resp.status": 200},
        {"http.resp.status": 302},
        {"http.resp.took_ms": False},
        {"http.req.method": "POST"},
        {"http.req.path": "/cart/"},
        {"http.req.id": ""},
        {"session": "x-liveness-probe"},
        {"session": "b05e0001-synthetic"},
        {"hostname": "another-pod"},
        {"container": "another-container"},
        {"timestamp": "invalid"},
    ],
)
def test_non_failures_and_ineligible_completions_cannot_supply_a_cart(change):
    assert result(logs({**failed(), **change}, event(10 * MS))) is None


def test_a_marked_cart_refusal_is_also_an_observed_failure():
    (pair,) = result(logs({**failed(), "http.resp.status": 403}, event(10 * MS)))["pairs"]
    assert pair["cart_status"] == 403


@pytest.mark.parametrize(
    "conflict",
    [
        event(11 * MS),
        event(10 * MS, status=500),
        event(10 * MS, user="other"),
        event(10 * MS, ms=7),
        event(7 * MS, "request error"),
        event(3 * MS, "request started"),
        event(1 * MS, "placing order"),
        event(11 * MS, "order placed"),
        json.dumps(event(10 * MS)).replace('{"timestamp"', '{"message": "request complete", "timestamp"'),
    ],
)
def test_conflicting_order_rows_on_a_later_page_remove_the_candidate(conflict):
    note = result(logs(failed(), event(10 * MS)), logs(conflict))
    assert note["cart_failures"] == 1 and not note["pairs"]


def test_conflicting_cart_or_reused_request_id_is_not_a_failure_witness():
    assert result(logs(failed(), event(10 * MS)), logs(failed(1))) is None
    assert result(logs(failed(), event(10 * MS, key="private-cart"))) is None


def test_trace_visibility_hidden_copy_and_out_of_scope_page():
    raw = record([logs(failed()), logs(event(10 * MS))])
    trace = review(raw)
    assert inspect(raw, trace)["inferred"] == 1
    trace["events"][1]["visible_from"] += 1
    assert inspect(raw, trace) is None
    assert inspect(raw, {**review(raw), "state": "abstain"}) is None
    msg = next(m for m in raw["messages"] if m.get("tool_call_id") == raw["tool_calls"][0]["tool_call_id"])
    raw["tool_calls"][0]["result"]["data"] = msg["content"]
    msg["content"] = "missing"
    assert inspect(raw, review(raw)) is None
    assert result(logs(failed(), start_time="2026-03-01T08:10:00Z")) is None
