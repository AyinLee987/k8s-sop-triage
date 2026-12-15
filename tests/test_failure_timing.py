"""Synthetic visible frontend pages only. No historical traces, scoring or service access."""

import copy
import json

import pytest
from test_frontend_failures import CHECKOUT, SECRET, done, pair, trace
from test_symptom_scope import fixture as symptom_fixture

from triage import failure_timing, symptom_scope
from triage.frontend_failures import evidence
from triage.trajectory import normalize, review

MS = 1_000_000
ELAPSED = "http.resp.took_ms"


def card(ms=290):
    error, final = pair()
    return [error, {**final, ELAPSED: ms}]


def cart():
    return [done(i, i * 1000, **{ELAPSED: (i + 1) * 3000}) for i in range(4)]


def ok(i, end=0, ms=180, **kwargs):
    fields = {
        "http.req.method": "POST",
        "http.req.path": CHECKOUT,
        "http.resp.status": 200,
        ELAPSED: ms,
        "session": f"other-{SECRET}",
        **kwargs,
    }
    return done(i, end, **fields)


def inputs(record):
    turns, events, valid = normalize(record)
    assert valid
    facts = evidence(record, events)
    return (
        record,
        {"turns": turns, "events": events, "state": "review"},
        {"separate": [dict(item, claim="root_causes.1") for item in facts]},
    )


def inspect(*pages):
    return failure_timing.inspect(*inputs(trace(*pages)))


@pytest.mark.parametrize("refusal", [False, True])
def test_integration_grouping_preserves_inputs_and_separates_span_from_elapsed(refusal):
    example, _, _ = symptom_fixture(refusal)
    fail = card() if refusal else cart()
    record = trace(fail, [ok(11, ms=179), ok(12, ms=180), ok(13, 600 * MS, 320)])
    record["messages"][:0] = example["messages"]
    record["result"] = record["messages"][-1]["content"] = example["result"]
    reviewed = review(record)
    scope = symptom_scope.inspect(record, reviewed, evidence(record, reviewed["events"]))
    args = record, reviewed, scope
    saved = copy.deepcopy(args)
    view = failure_timing.inspect(*args)
    assert args == saved
    assert view["visible_from"] == 3
    assert view["failed"] == {
        "call": 1,
        "visible_from": 2,
        "count": len(fail) if not refusal else 1,
        "span_ms": 0 if refusal else 1,
        "min_ms": 290 if refusal else 3000,
        "max_ms": 290 if refusal else 12000,
    }
    assert view["method"] == ("POST" if refusal else "GET")
    assert view["checkout"] == {
        "count": 3,
        "min_ms": 179,
        "max_ms": 320,
        "slow_180ms": 2,
        "slow_overlap": 1,
        "slow_boundary": 0,
        "slow_separate": 1,
        "overlap": 2,
        "boundary": 0,
        "separate": 1,
        "missing": 0,
        "unidentified": False,
        "conflict_pages": [],
        "pages": [
            {
                "call": 2,
                "visible_from": 3,
                "count": 3,
                "missing": 0,
                "unidentified": False,
            }
        ],
    }
    text = failure_timing.markdown(view)
    assert "无法证明因果" in text and "不能排除关联" in text and "1 毫秒" in text
    assert "第 3 轮" in text and "#2" in text and "#1" in text
    for secret in (SECRET, "2026-", "frontend-abc", "visa_electron", "example"):
        assert secret not in text + json.dumps(view)


@pytest.mark.parametrize(
    ("gap", "bucket"),
    [
        (-1, "overlap"),
        (0, "boundary"),
        (1, "boundary"),
        (MS, "boundary"),
        (MS + 1, "separate"),
    ],
)
def test_intervals_on_either_side_of_a_failure_use_nanoseconds_and_integer_uncertainty(gap, bucket):
    # A rejection ends at t=0.5 ms. Move a later success's start, and an
    # earlier success's end, across the same one-millisecond uncertainty band.
    after = ok(11, 200 * MS + 500_000 + gap, 200)
    before = ok(12, timestamp=f"2026-01-01T07:59:59.{710_500_000 - gap:09d}+08:00")
    check = inspect([*card(), after, before])["checkout"]
    assert check[bucket] == 2
    assert check["slow_" + bucket] == 2
    assert check["overlap"] + check["boundary"] + check["separate"] == 2


def test_only_fast_orders_overlap():
    view = inspect(card(), [ok(11, ms=179), ok(12, end=800 * MS, ms=180)])
    check = view["checkout"]
    assert check["slow_overlap"] == 0 and check["overlap"] == 1
    assert check["slow_separate"] == check["slow_180ms"] == 1
    assert "慢下单估计重叠 0 笔" in failure_timing.markdown(view)


def test_disjoint_failure_intervals_do_not_create_an_artificial_envelope():
    failures = [done(i, offset, **{ELAPSED: 0}) for i, offset in enumerate([0, 1, 2 * MS])]
    check = inspect(failures, [ok(11, MS, 0)])["checkout"]
    assert check["boundary"] == 1 and check["overlap"] == 0


def test_deduplicated_by_request_at_earliest_complete_page_not_metadata_order():
    record = trace([ok(11), ok(11)], [*card(), ok(11), ok(12)], [ok(11), ok(12)], [ok(13)])
    record["tool_calls"].reverse()
    view = failure_timing.inspect(*inputs(record))
    assert view["visible_from"] == 5
    assert view["failed"]["call"] == 3
    assert view["checkout"]["count"] == 3
    assert [(p["call"], p["visible_from"], p["count"]) for p in view["checkout"]["pages"]] == [
        (4, 2, 1),
        (3, 3, 1),
        (1, 5, 1),
    ]


def test_unseen_future_pages_and_another_pod_are_not_part_of_sample():
    record = trace(card(), [ok(11)], [ok(12)])
    request = record["messages"][2]["tool_calls"][0]["function"]
    request["arguments"] = request["arguments"].replace("frontend-abc", "frontend-another")
    _, reviewed, scope = inputs(record)
    reviewed["turns"] = 3
    view = failure_timing.inspect(record, reviewed, scope)
    assert view["visible_from"] == 2 and not view["checkout"]["pages"]
    assert view["checkout"]["count"] == 0 and "无法判断" in failure_timing.markdown(view)
    for field in (
        "min_ms",
        "max_ms",
        "slow_180ms",
        "overlap",
        "boundary",
        "separate",
        "slow_overlap",
        "slow_boundary",
        "slow_separate",
    ):
        assert view["checkout"][field] is None


@pytest.mark.parametrize(
    "params",
    [
        {"session": "other"},
        {"timestamp": "invalid"},
        {"http.resp.status": "503"},
        {"http.req.method": "GET"},
        {ELAPSED: 181},
        {ELAPSED: 180.0},
        {"message": "request error"},
        {"error": "unexpected failure"},
    ],
)
def test_success_conflicts_do_not_cherry_pick_a_complete_copy(params):
    view = inspect(card(), [ok(11), ok(12)], [ok(11, **params)])
    check = view["checkout"]
    assert check["count"] == check["missing"] == 1
    assert check["pages"][0]["missing"] == 1
    assert check["conflict_pages"] == [
        {"call": 2, "visible_from": 3},
        {"call": 3, "visible_from": 4},
    ]
    assert view["visible_from"] == 4
    assert "证据冲突" in failure_timing.markdown(view) and "完整记录回看" in failure_timing.markdown(view)


def test_missing_timing_or_identity_is_not_a_fast_or_disjoint_request():
    incomplete = ok(11)
    del incomplete[ELAPSED]
    view = inspect(
        card(),
        [
            incomplete,
            ok(12, timestamp=None),
            ok(13, session=" "),
            ok(14, **{"http.req.id": None}),
        ],
    )
    check = view["checkout"]
    assert check["count"] == 0 and check["missing"] == 2 and check["unidentified"]
    assert check["slow_180ms"] is None and check["separate"] is None


def test_id_shared_by_distinct_targets_is_not_a_successful_repeat():
    record = trace([*card(), ok(11)], [ok(11)])
    request = record["messages"][2]["tool_calls"][0]["function"]
    request["arguments"] = request["arguments"].replace("frontend-abc", "frontend-another")
    view = failure_timing.inspect(*inputs(record))
    assert view["checkout"]["count"] == 0 and view["checkout"]["missing"] == 1
    assert view["visible_from"] == 3


def test_reject_probes_other_routes_containers_unknown_status_and_footer_content():
    bar = "=" * 80
    rows = [
        ok(11, session="00000000-0000-4000-8000-00000000A001"),
        ok(12, session="B05E0001-test"),
        ok(13, container="sidecar"),
        ok(14, **{"http.req.path": "/cart"}),
        ok(15, **{"http.resp.status": 201}),
        ok(16, **{"http.req.method": "GET"}),
        '{"session":"duplicate",' + json.dumps(ok(17))[1:],
        bar,
        "LOG QUERY METADATA",
        bar,
        "- Pod: frontend-abc",
        "- Namespace: boutique",
        "Total logs found before filtering: 7",
        "Display: Showing all 7 logs",
        ok(18),
        bar,
    ]
    check = inspect(card(), rows)["checkout"]
    assert not check["count"] and not check["pages"]


@pytest.mark.parametrize("bad", [True, -1, 2.0, "2", 2**63, None, {}, []])
def test_invalid_durations_cannot_be_used_to_reconstruct_a_request(bad):
    failed = cart()
    failed[-1][ELAPSED] = bad
    assert inspect(failed) is None
    check = inspect(card(), [ok(11, ms=bad)])["checkout"]
    assert not check["count"] and check["missing"] == 1


def test_no_completing_or_enlarging_a_failure_group_from_another_page():
    error, final = card()
    assert not inspect([error], [final])
    assert not inspect(cart()[:2], cart()[2:])
    plain = {k: v for k, v in final.items() if k != ELAPSED}
    assert not inspect([error, plain], [final])
    assert not inspect(cart(), [{**cart()[0], ELAPSED: 9999}])


def test_independent_failure_on_same_page_does_not_change_burst_membership():
    extra = done(11, 10 * MS, **{ELAPSED: 20})
    view = inspect([*cart(), extra])
    assert view["failed"]["count"] == 4
    assert view["failed"]["min_ms"] == 3000
    assert view["failed"]["max_ms"] == 12000
    assert not inspect([*cart(), extra], [{**extra, ELAPSED: 21}])


def test_repeated_subset_of_earlier_burst_cannot_supply_the_next_bursts_method_or_duration():
    early = [done(i, **{ELAPSED: 5}) for i in range(4)]
    later = [done(i, 700 * MS, **{"http.req.method": "POST", ELAPSED: 615}) for i in range(4, 7)]
    extra = done(7, 900 * MS, **{"http.req.method": "POST", ELAPSED: 410})
    raw = trace(early, [*early[:3], *later, extra, ok(8, 700 * MS, 300)])
    _, reviewed, scope = inputs(raw)
    facts = evidence(raw, reviewed["events"])
    assert [(f["call"], f["count"]) for f in facts] == [(1, 4), (2, 3)]
    assert all(set(f) == {"kind", "call", "visible_from", "path", "count", "span_ms"} for f in facts)
    scope["separate"] = scope["separate"][1:]
    view = failure_timing.inspect(raw, reviewed, scope)
    assert view["method"] == "POST"
    assert view["failed"]["min_ms"] == view["failed"]["max_ms"] == 615
    assert view["checkout"]["slow_overlap"] == 1
    assert view["checkout"]["separate"] == 0
    assert SECRET not in json.dumps([facts, view]) + failure_timing.markdown(view)


def test_equal_size_bursts_with_no_unique_link_still_abstain():
    early = [done(i, **{ELAPSED: 5}) for i in range(3)]
    later = [done(i, 700 * MS, **{"http.req.method": "POST", ELAPSED: 615}) for i in range(4, 7)]
    raw, reviewed, scope = inputs(trace([*early, *later]))
    assert len(scope["separate"]) == 2
    assert scope["separate"][0] == scope["separate"][1]
    scope["separate"] = scope["separate"][:1]
    assert failure_timing.inspect(raw, reviewed, scope) is None


@pytest.mark.parametrize(
    "change",
    [
        {"claim": SECRET},
        {"path": "/"},
        {"kind": "other"},
        {"span_ms": 1},
        {"span_ms": False},
        {"count": True},
        {"count": 2},
        {"call": 2},
        {"visible_from": 3},
    ],
)
def test_declines_wrong_scope_or_unlinked_results(change):
    record, reviewed, scope = inputs(trace(card(), [ok(11)]))
    assert failure_timing.inspect(record, {**reviewed, "state": "unlinked"}, scope) is None
    assert failure_timing.inspect(record, reviewed, None) is None
    scope["separate"][0].update(change)
    assert failure_timing.inspect(record, reviewed, scope) is None
    assert not failure_timing.markdown(None)


def sample_report(*pages, refusal=False):
    example = symptom_fixture(refusal)[0]
    record = trace(*pages)
    record["messages"][:0] = example["messages"]
    record["result"] = record["messages"][-1]["content"] = example["result"]
    return record


@pytest.mark.parametrize("refusal", [True, False])
def test_draft_is_grounded_in_a_final_answer_and_reveals_no_identifiers(refusal):
    raw = sample_report(card() if refusal else cart(), [ok(10), ok(11, ms=310)], refusal=refusal)
    trace_view = review(raw)
    scope = symptom_scope.inspect(raw, trace_view, evidence(raw, trace_view["events"]))
    view = failure_timing.inspect(raw, trace_view, scope)
    draft = view["draft"]
    assert draft["report_turn"] == 3 and draft["field"] == "root_causes.1.explains"
    replacement = draft["proposed_explains"]
    assert ("拒卡错误" in replacement) == refusal
    assert ("摘要中 5xx 为零" in replacement) != refusal
    assert "180–310 毫秒" in replacement and "无法量化" in replacement
    assert "0%" not in replacement and "监控窗口之外" not in replacement and SECRET not in replacement
    assert replacement in failure_timing.markdown(view)
    raw["messages"][-1]["content"] = "different answer"
    assert not failure_timing.inspect(raw, trace_view, scope)["draft"]
    raw["messages"][-1]["content"] = raw["result"] = "stale claim"
    assert not failure_timing.inspect(raw, trace_view, scope)["draft"]


@pytest.mark.parametrize(
    "extra", [[], [ok(11), ok(11, ms=181)], [ok(11), ok(12, session="")], [ok(11), ok(12, ms=None)]]
)
def test_incomplete_comparison_can_show_timing_without_a_suggested_sentence(extra):
    raw = sample_report(cart(), extra or ["no rows"])
    view = failure_timing.inspect(raw, *inputs(raw)[1:])
    assert view["draft"] is None and "建议改写" not in failure_timing.markdown(view)
