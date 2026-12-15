"""Only tool responses linked to the conversation count toward the coverage check."""

import copy
import json

import pytest
from test_failure_timing import ELAPSED, ok
from test_frontend_failures import SECRET, done, trace
from test_symptom_scope import fixture

from triage import population
from triage.trajectory import review


def observed(*pages, **options):
    record = trace(*pages, **options)
    sample = fixture(False)[0]
    record["messages"][:0] = sample["messages"]
    return record


def inspect(record):
    return population.inspect(record, review(record))


def failed(i, **fields):
    return done(i, **{ELAPSED: 109, **fields})


def test_first_notice_uses_visible_order_and_same_request_only_once():
    orders = [ok(i, ms=482) for i in range(9)]
    record = observed(orders[:5], orders[4:8], orders, [*orders, failed(20), failed(21)])
    record["tool_calls"].reverse()
    original = copy.deepcopy(record)
    note = inspect(record)
    assert original == record
    assert [p["calls"] for p in note["history"]] == [[4], [3], [2], [1]]
    assert [p["count"] for p in note["history"]] == [5, 8, 9, 11]
    assert [p["unmatched_min"] for p in note["history"]] == [0, 0, 1, 3]
    assert note["first_visible"] == 4 and note["unmatched_min"] == 3
    proof = note["history"][-1]["excess"]
    assert [(p["kind"], p["excess"]) for p in proof] == [("other_5xx", 2), ("order_ok", 1)]
    text = population.markdown(note)
    assert "第 4 轮" in text and "第 5 轮" in text and "至少 3 条" in text
    assert "返回 2xx" in text and "核对监控" in text
    for sentinel in (SECRET, "frontend-abc", "2026-", "root_causes", "/cart"):
        assert sentinel not in text + json.dumps(note)


def test_same_turn_never_discloses_order_or_cherry_picks_a_contradictory_reply():
    record = observed([failed(0)], [failed(0, **{ELAPSED: 110}), failed(1)])
    user, call1, response1, call2, response2, last = record["messages"]
    call1["tool_calls"].extend(call2["tool_calls"])
    record["messages"] = [user, call1, response2, response1, last]
    note = inspect(record)
    assert note["first_visible"] == 2 and len(note["history"]) == 1
    assert note["count"] == note["unmatched_min"] == 1
    assert note["history"][0]["calls"] == [1, 2]


def test_real_conflict_is_retracted_and_repeating_old_page_cannot_revive_it():
    first, second = failed(1), failed(1, **{"http.resp.status": 200})
    assert inspect(observed([first], [second], [first])) is None
    assert inspect(observed([first], [failed(1, session="")])) is None
    assert inspect(observed([first], [failed(1, **{ELAPSED: -1})])) is None
    record = observed([first], [first])
    request = record["messages"][3]["tool_calls"][0]["function"]
    request["arguments"] = request["arguments"].replace("frontend-abc", "frontend-another")
    assert inspect(record) is None


def test_checkout_median_limits_fast_orders_even_when_total_would_fit():
    orders = [ok(i, ms=83) for i in range(7)]
    note = inspect(observed(orders))
    assert note["unmatched_min"] >= 3
    assert note["history"][0]["excess"] == [{"kind": "fast_orders", "count": 7, "capacity": 4, "excess": 3}]


def test_equivalent_durations_follow_observation_conversion_and_deduplication():
    record = observed(
        [failed(1, **{ELAPSED: "109.0"}), failed(2, **{ELAPSED: 179.95})],
        [failed(1), failed(3, **{ELAPSED: 180.0})],
    )
    note = inspect(record)
    assert note["count"] == note["unmatched_min"] == 3


@pytest.mark.parametrize(
    "changes",
    [
        {"http.req.id": ""},
        {"http.req.id": " x"},
        {"session": " "},
        {"session": None},
        {"session": "b05e0001-checkout"},
        {"session": "00000000-0000-4000-8000-00000000a001"},
        {"container": "sidecar"},
        {"timestamp": "never"},
        {"http.req.method": "GET", "http.req.path": "/cart/checkout"},
        {"http.resp.status": 599.0},
        {"http.req.path": "bad"},
        {"message": "request error"},
        *[{ELAPSED: ms} for ms in (True, -1, [], None, "nan", "1e2", 2**63, 10**500)],
    ],
)
def test_partial_ambiguous_and_non_user_records_do_not_contribute(changes):
    record = observed([failed(1, **changes), '{"session":"duplicate",' + json.dumps(failed(2))[1:]])
    assert not inspect(record)


@pytest.mark.parametrize("code", [301, 400, 499])
def test_legacy_checkout_status_disagreement_does_not_generate_a_note(code):
    ambiguous = [ok(i, **{"http.resp.status": code}) for i in range(70)]
    assert not inspect(observed(ambiguous))


@pytest.mark.parametrize(
    "params",
    [
        {"previous": True},
        {"previous_logs": True},
        {"all_containers": True},
        {"container": "wrong"},
        {"status": "error"},
        {"pod_name": "cartservice-ab"},
        {"namespace": "elsewhere"},
    ],
)
def test_no_estimate_for_different_sources_or_invisible_backend_calls(params):
    assert not inspect(observed([failed(1)], **params))
    record = observed(["nothing"])
    record["tool_calls"][0]["result"]["data"] = json.dumps(failed(3))
    assert not inspect(record)


def test_unknown_or_ambiguous_measurement_and_unusable_history():
    record = observed([failed(1)])
    assert inspect(record)  # malformed final report does not invalidate the measurement itself
    assert not inspect(dict(record, record_only=True))
    assert not inspect(dict(record, error="failed"))
    assert not inspect(dict(record, messages=record["messages"][1:]))
    assert not inspect(dict(record, messages=record["messages"][:1] + record["messages"]))
    assert not inspect(dict(record, messages=record["messages"][:-1]))
    record["messages"][2]["tool_call_id"] = "missing"
    assert not inspect(record)


def test_percentile_evidence_can_arrive_earlier_and_is_not_added_to_overlapping_failures():
    from test_population_ranks import record as summary

    # Among 250 requests the p99 can have at most two strictly larger rounded values.
    # The last four errors are also in the slow tail. The two bounds cannot be added.
    rows = [failed(i, **{ELAPSED: 499, "http.resp.status": 200}) for i in range(3)]
    bad = [failed(10 + i, **{ELAPSED: 499}) for i in range(4)]
    raw = trace(rows[:2], rows, bad)
    raw["messages"][:0] = summary(250, 11, 0, (8, 12, 400))["messages"]
    view = inspect(raw)
    assert view["first_visible"] == 3
    assert [p["count_min"] for p in view["history"]] == [0, 0, 4]
    assert [p["unmatched_min"] for p in view["history"]] == [0, 1, 5]
    assert view["history"][-1]["ranks"]["witness"]["capacity"] == 2
    text = population.markdown(view)
    assert "99 分位" in text and "第 248 项" in text and "至少 5 条" in text
