"""Synthetic tool transcripts only. No source results, models or cluster needed."""

import json

import pytest

from triage.frontend_failures import evidence
from triage.trajectory import normalize

SECRET = "not-for-export"
REFUSAL = "rpc Code(400) cannot process visa_electron credit cards. Only VISA or MasterCard is accepted."
CHECKOUT = "/cart/checkout"
CARD = {"kind": "card_rejection", "call": 1, "visible_from": 2, "path": CHECKOUT, "count": 1, "span_ms": 0}
BURST = {"kind": "http_500_burst", "call": 1, "visible_from": 2, "path": "/cart", "count": 3, "span_ms": 1}


def done(i, ns=0, **changes):
    return {"http.req.id": f"{SECRET}-{i}", "http.req.method": "GET", "http.req.path": "/cart",
            "session": SECRET, "message": "request complete", "http.resp.status": 500,
            "timestamp": f"2026-01-01T00:00:00.{ns:09d}Z", **changes}


def burst():
    return [done(1), done(2, 123), done(3, 999_999)]


def pair(i=1):
    final = done(i, 500_000, **{"http.req.method": "POST", "http.req.path": CHECKOUT})
    error = {**final, "message": "request error", "error": REFUSAL, "timestamp": done(i)["timestamp"]}
    del error["http.resp.status"]
    return [error, final]


def text(rows):
    return "\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows)


def trace(*pages, status="success", **params):
    messages, calls = [], []
    for i, page in enumerate(pages):
        args = {"namespace": "boutique", "pod_name": "frontend-abc", **params}
        tool, cid = "fetch_pod_logs", str(i)
        request = {"id": cid, "function": {"name": tool, "arguments": json.dumps(args)}}
        messages.append({"role": "assistant", "tool_calls": [request]})
        messages.append({"role": "tool", "tool_call_id": cid, "name": tool, "content": text(page)})
        calls.append({"tool_name": tool, "tool_call_id": cid, "result": {"status": status, "data": text(burst())}})
    messages.append({"role": "assistant", "content": SECRET})
    return {"messages": messages, "tool_calls": calls, "result": SECRET}


def facts(record):
    return evidence(record, normalize(record)[1])


def test_first_supporting_page_deduplicates_and_exports_fixed_fields_only():
    rows = burst()
    record = trace(rows[:2], rows, rows, rows)
    record["tool_calls"].reverse()
    record["conversation_history"] = record.pop("messages")
    assert facts(record) == [{**BURST, "call": 3, "visible_from": 3}]
    assert not facts(trace(rows[:2], rows[2:]))
    assert not facts(trace(rows[:2] * 3))


def test_parallel_returns_are_joined_by_id_not_position_or_unseen_data():
    record = trace(["no results"], burst())
    req1, rsp1, req2, rsp2, final = record["messages"]
    req1["tool_calls"].extend(req2["tool_calls"])
    record["messages"] = [req1, rsp2, rsp1, final]
    assert facts(record) == [{**BURST, "call": 2}]
    record["messages"].pop()
    assert not facts(record)


def test_exact_nanosecond_cutoff_across_offsets_and_no_chaining():
    first = done(1, timestamp="2025-12-31T23:59:59.999Z")
    second = done(2, timestamp="2026-01-01T08:00:00+08:00")
    assert facts(trace([second, done(3, 1_000_000), first])) == [{**BURST, "span_ms": 2}]
    assert not facts(trace([first, second, done(3, 1_000_001)]))
    assert not facts(trace([done(1), done(2, 2_000_000), done(3, 4_000_000)]))
    assert facts(trace([done(1), done(2), done(3)])) == [{**BURST, "span_ms": 0}]


def test_outlier_does_not_hide_disjoint_clusters():
    times = [0, 1_900_000, 2_100_000, 2_200_000, 5_000_000, 5_000_001, 6_000_001]
    assert facts(trace([done(i, t) for i, t in enumerate(times)])) == [BURST, {**BURST, "span_ms": 2}]


@pytest.mark.parametrize("field,value", [
    ("http.req.id", None), ("http.req.id", " "), ("http.req.id", []), ("http.req.method", "POST"),
    ("http.req.path", "/"), ("http.resp.status", 502), ("http.resp.status", 500.0),
    ("session", ""), ("session", {}), ("session", "b05e0001-probe"),
    ("session", "00000000-0000-4000-8000-00000000a001"), ("session", "00000000-0000-4000-8000-00000000a002"),
    ("timestamp", "2026-01-01T00:00:00"), ("timestamp", "2026-02-31T00:00:00Z"),
    ("timestamp", "2026-01-01T00:00:00.0000000001Z"), ("timestamp", []), ("container", "log-shipper"),
])
def test_bad_rows_mixed_methods_and_synthetic_sessions_are_not_counted(field, value):
    rows = burst()
    rows[-1][field] = value
    assert not facts(trace(rows))


@pytest.mark.parametrize("change", [
    {"http.resp.status": 200}, {"session": "someone-else"}, {"http.req.method": "POST"},
    {"http.req.path": "/other"}, {"timestamp": "2026-01-01T00:00:02Z"},
])
def test_conflicts_disqualify_the_request_even_on_another_visible_page(change):
    bad = {**done(1), **change}
    assert not facts(trace(burst() + [bad]))
    assert not facts(trace(burst(), [bad]))


def test_unknown_routes_duplicate_json_keys_and_footer_cannot_supply_evidence():
    assert not facts(trace([done(i, **{"http.req.path": "/" + SECRET}) for i in range(3)]))
    duplicate = '{"session":"duplicate",' + json.dumps(done(3))[1:]
    assert not facts(trace([done(1), "broken", "[]", done(2), duplicate]))
    bar = "=" * 80
    foot = [bar, "LOG QUERY METADATA", bar, "Total logs found before filtering: 3",
            "Display: Showing 3", *burst(), bar]
    echo = [*pair(), "The tool call output follows on the next line."]
    assert not facts(trace(echo + ["no results"] + foot))
    assert not facts(trace(["no results"] + foot[:-1]))


@pytest.mark.parametrize("params", [
    {"namespace": "different"}, {"pod_name": "cartservice-abc"}, {"pod_name": "unrelated-frontend"},
    {"status": "error"}, {"status": "no_data"}, {"container_name": "log-shipper"},
    {"previous": True}, {"all_containers": True},
])
def test_only_successful_current_frontend_pages(params):
    assert not facts(trace(burst(), pair(4), **params))


def test_same_page_rejection_can_be_reversed_and_repeated_but_not_stitched():
    error, final = pair()
    assert facts(trace([final, error, error], [error, final])) == [CARD]
    assert facts(trace([*pair(), *pair(2)])) == [CARD, CARD]
    assert facts(trace([error, {**final, "http.resp.status": "500"}])) == [CARD]
    assert not facts(trace([error], [final]))
    assert not facts(trace([error, final, {**error, "error": "unrelated"}]))
    assert not facts(trace([{**r, "session": "b05e0001-cart"} for r in pair()]))


@pytest.mark.parametrize("i,field,value", [
    (0, "message", "debug"), (0, "http.req.id", "unrelated"), (0, "session", "unrelated"),
    (0, "error", REFUSAL.replace("400", "1400")), (0, "error", REFUSAL.replace("cannot", "can")),
    (0, "error", REFUSAL.replace("400", "400.5")), (0, "error", REFUSAL.replace("Only", "Not only")),
    (0, "error", REFUSAL.replace("MasterCard", "cash")), (0, "error", {"message": REFUSAL}),
    (0, "http.req.method", "GET"), (0, "http.req.path", "/cart"), (1, "http.resp.status", 503),
    (1, "http.req.method", "GET"), (1, "http.req.path", "/cart"), (1, "session", None),
    (0, "timestamp", None), (1, "timestamp", ""), (0, "timestamp", done(1, 500_001)["timestamp"]),
])
def test_single_rejection_requires_matching_identity_route_status_time_and_reason(i, field, value):
    rows = pair()
    rows[i][field] = value
    rows[i]["unrelated"] = REFUSAL
    assert not facts(trace(rows))


@pytest.mark.parametrize(
    "reason",
    [
        "upstream timeout in 400 ms. Cached response: cannot process visa_electron credit cards. Only VISA or MasterCard is accepted.",
        "rpc Code(400) cannot process visa_electron due to a timeout. Only VISA or MasterCard is accepted.",
        "rpc Code(400) database unavailable. Cached response: cannot process visa_electron credit cards. Only VISA or MasterCard is accepted.",
        "rpc Code(400) cannot process visa_electron credit cards. Only VISA or MasterCard is accepted. Not the cause.",
    ],
)
def test_card_code_and_policy_form_one_error(reason):
    error, final = pair()
    assert not facts(trace([{**error, "error": reason}, final]))


def test_rejection_is_tied_to_request_duration_when_available():
    error, final = pair()
    error["error"] = (
        "failed to charge: rpc error: code = Code(400) desc = Sorry, we " + REFUSAL.split(") ")[1]
    )
    final["http.resp.took_ms"] = 0
    assert facts(trace([error, final])) == [CARD]  # sub-millisecond request, rounded down
    for duration in (-1, False, None, "2"):
        assert not facts(trace([error, {**final, "http.resp.took_ms": duration}]))
    for old in ("2025-12-31T23:59:59.999500000Z", "2020-01-01T00:00:00Z"):
        assert not facts(trace([{**error, "timestamp": old}, final]))


@pytest.mark.parametrize("field", ["Pod", "Namespace"])
def test_footer_when_present_must_match_the_requested_frontend(field):
    bar = "=" * 80
    page = [
        *pair(),
        bar,
        "LOG QUERY METADATA",
        bar,
        "- Pod: frontend-abc",
        "- Namespace: boutique",
        "Total logs found before filtering: 2",
        "Display: Showing all 2 logs",
        bar,
    ]
    assert facts(trace(page)) == [CARD]
    page.insert(-1, f"- {field}: unrelated")
    assert not facts(trace(page))
    page.remove("- Pod: frontend-abc" if field == "Pod" else "- Namespace: boutique")
    assert not facts(trace(page))


def _links(pages, cause, explains):
    from triage.trajectory import review

    data = trace(*pages)
    item = {"object": "checkoutservice", "role": "secondary", "cause": cause, "explains": explains}
    data["result"] = data["messages"][-1]["content"] = json.dumps({"root_causes": [item]})
    [flag] = review(data)["findings"]
    return flag["calls"]


@pytest.mark.parametrize(
    "text",
    [
        "3 个 /cart-session HTTP 500",
        "3 个 /cart/checkout HTTP 500",
        "3 个 /cart 500 ms",
        "3 个 /cart 500 毫秒",
        "3 个 /cart 请求耗时 500 ms",
        "3 个 /cart 500（ms）",
        "3 个 /cart 500.01",
        "未确认 3 个 /cart HTTP 500",
        "13 个 /cart 500",
    ],
)
def test_burst_links_require_a_complete_status_phrase(text):
    assert not _links([burst()], "滚动更新期间短暂异常", text)


def test_links_do_not_pick_an_arbitrary_failure_or_denied_cause():
    assert _links([burst()], "滚动更新期间短暂异常", "3 个 /cart HTTP 500") == [1]
    assert not _links([burst(), [done(i) for i in (4, 5, 6)]], "滚动更新期间短暂异常", "3 个 /cart HTTP 500")
    assert _links([pair()], "拒收 visa_electron 卡种", "1 个 HTTP 500") == [1]
    assert not _links([pair()], "并非拒收 visa_electron 卡种", "1 个 HTTP 500")
    assert not _links([pair(), pair(2)], "拒收 visa_electron 卡种", "1 个 HTTP 500")


@pytest.mark.parametrize("zone", ["-00:00", "+15:00", "+00:60"])
def test_ambiguous_or_impossible_offsets_cannot_timestamp_a_rejection(zone):
    rows = pair()
    for row in rows:
        row["timestamp"] = row["timestamp"][:-1] + zone
    assert not facts(trace(rows))


def test_ambiguous_same_id_or_wrong_level_withdraws_an_otherwise_valid_card_pair():
    error, completed = pair()
    assert facts(trace([error, completed])) == [CARD]
    wire = json.dumps(error)
    bad = '{"error":"unavailable",' + wire[1:]
    for extra in (bad, {**error, "level": "warning"}, {**error, "severity": "info"}):
        assert not facts(trace([error, completed, extra]))
    assert not facts(trace([{**error, "error": "unavailable: cached response: " + REFUSAL}, completed]))
