"""Handwritten frontend tool results. No archived traces or live traffic."""

import json
from copy import deepcopy

import pytest
from test_log_coverage import page, record

from triage.redirect_history import sequences
from triage.trajectory import review

MS = 1_000_000
POD = "frontend-private-instance"
PRODUCT = "/product/MOCK123456"


def request(key, at, method, path, code, user="private-session", duration=MS + 300):
    fields = {
        "session": user,
        "http.req.id": "private-" + key,
        "http.req.method": method,
        "http.req.path": path,
        "severity": "debug",
    }

    def clock(t):
        second, ns = divmod(1_000 * MS + t, 1_000 * MS)
        return f"2026-03-01T08:00:{second:02d}.{ns:09d}Z"

    return [
        {**fields, "message": "request started", "timestamp": clock(at)},
        {
            **fields,
            "message": "request complete",
            "timestamp": clock(at + duration),
            "http.resp.status": code,
            "http.resp.took_ms": duration // MS,
        },
    ]


def hops(prefix="", *, user="private-session", at=0, first=MS, second=MS, code=200):
    post = at + MS + 300 + first
    cart = post + MS + 300 + second
    return [
        *request(prefix + "p", at, "GET", PRODUCT, 200, user),
        *request(prefix + "w", post, "POST", "/cart", 302, user),
        *request(prefix + "v", cart, "GET", "/cart", code, user),
    ]


def logs(*rows, pod=POD, **params):
    return page(*(r if isinstance(r, str) else json.dumps(r) for r in rows), pod_name=pod, **params)


def history(*queries):
    raw = record(*([q] for q in queries), obj="frontend")
    for call, (params, payload) in zip(raw["tool_calls"], queries, strict=True):
        call["result"].update(data=payload, params=deepcopy(params))
    return raw


def result(*queries):
    raw = history(*queries)
    return sequences(raw, review(raw))


def test_anonymous_lines_on_one_partial_page_with_other_session_interleaved():
    a = hops(code=500, first=0, second=5 * MS)
    b = hops("b", user="private-other")
    error = {**a[4], "message": "request error", "severity": "error"}
    rows = [item for pair in zip(a, b, strict=True) for item in pair]
    rows.insert(9, error)
    raw = history(logs(*(POD + "/server: " + json.dumps(r) for r in rows), omitted=30))
    trace = review(raw)
    snapshot = deepcopy((raw, trace))
    output = sequences(raw, trace)
    assert (raw, trace) == snapshot
    assert output == [
        {
            "call": 1,
            "visible_from": 2,
            "product": [1, 3],
            "post": [5, 7],
            "cart": [9, 12],
            "status": 500,
            "product_gap_ns": 0,
            "cart_gap_ns": 5 * MS,
        },
        {
            "call": 1,
            "visible_from": 2,
            "product": [2, 4],
            "post": [6, 8],
            "cart": [11, 13],
            "status": 200,
            "product_gap_ns": MS,
            "cart_gap_ns": MS,
        },
    ]
    for private in ("private", "MOCK", "2026-", "08:00", "internal-call"):
        assert private not in json.dumps(output)


@pytest.mark.parametrize("gap,allowed", [(-1, False), (0, True), (5 * MS, True), (5 * MS + 1, False)])
@pytest.mark.parametrize("where", ["first", "second"])
def test_exact_gap_bounds(where, gap, allowed):
    assert bool(result(logs(*hops(**{where: gap})))) is allowed


@pytest.mark.parametrize(
    "index,field,value",
    [
        (0, "http.req.id", "replacement"),
        (3, "http.req.id", "private-p"),
        (1, "http.resp.status", 302),
        (3, "http.resp.status", "302"),
        (5, "http.resp.status", 404),
        (5, "http.resp.status", 200.0),
        (1, "http.resp.took_ms", 0),
        (1, "http.resp.took_ms", 1.0),
        (3, "http.resp.took_ms", True),
        (4, "http.resp.took_ms", 0),
        (2, "http.resp.status", 302),
        (2, "http.req.method", "GET"),
        (4, "session", "other"),
        (5, "timestamp", "2026-03-01T08:00:01.00001Z"),
        (2, "time", 1),
        (1, "timestamp", None),
        (0, "hostname", "unrelated"),
        (2, "namespace", "other"),
        (2, "container", "sidecar"),
        (0, "severity", "error"),
        (3, "http.resp.location", PRODUCT),
    ],
)
def test_broken_boundary_cannot_contribute(index, field, value):
    rows = hops()
    rows[index][field] = value
    assert result(logs(*rows)) == []


@pytest.mark.parametrize("path", ["/product/short", PRODUCT + "A", PRODUCT.lower(), PRODUCT + "?id=1", "/"])
def test_exact_product_route(path):
    rows = hops()
    for row in rows[:2]:
        row["http.req.path"] = path
    assert result(logs(*rows)) == []


def test_never_splice_or_infer_and_reject_id_reuse():
    rows = hops()
    for i in range(6):
        assert result(logs(*rows[:i], *rows[i + 1 :]), logs(rows[i])) == []
    for row in rows[2:4]:
        row["http.req.id"] = rows[0]["http.req.id"]
    assert result(logs(*rows)) == []
    assert result(logs(*hops(user="b05e0001-synthetic"))) == []
    assert result(logs(*hops(user="x-readiness-probe"))) == []


def test_exact_copies_do_not_add_votes_and_one_session_gets_one_earliest_sequence():
    rows = hops()
    duplicate = logs(*rows, *rows)
    assert result(duplicate, duplicate) == result(logs(*rows))
    later = hops("later", at=30 * MS, code=500)
    assert len(result(logs(*rows, *later))) == 1
    (only,) = result(logs(*later), logs(*rows), logs(*rows))
    assert (only["call"], only["visible_from"], only["status"]) == (2, 3, 200)


@pytest.mark.parametrize(
    "field,value",
    [
        ("session", "changed"),
        ("http.resp.status", 500),
        ("http.resp.took_ms", 90),
        ("http.req.path", "/"),
        ("timestamp", "2026-03-01T08:00:02Z"),
    ],
)
def test_same_or_other_page_conflicting_observations_veto(field, value):
    rows = hops()
    clash = {**rows[5], field: value}
    assert result(logs(*rows, clash)) == []
    assert result(logs(*rows), logs(clash)) == []
    assert result(logs(*rows), logs(*rows, pod="frontend-private-second")) == []


def test_competing_requests_even_if_partial_or_spanning_the_entire_candidate():
    rows = hops()
    other = request("other", 2 * MS, "GET", "/", 200)
    assert result(logs(*rows[:2], *other, *rows[2:])) == []
    assert result(logs(*rows), logs(other[0])) == []
    spanning = request("span", -MS, "GET", "/", 200, duration=10 * MS)
    assert result(logs(*rows), logs(*spanning)) == []
    assert result(logs(*rows), logs(spanning[1])) == []
    assert result(logs(*rows, *hops("parallel"))) == []
    assert result(logs(*rows), logs(*hops("parallel"))) == []


@pytest.mark.parametrize("target", [PRODUCT, "/", "/cart/checkout"])
def test_another_sessions_immediate_alternative_blocks_a_general_correction(target):
    rows = hops()
    alternative = hops("other", user="other-session")
    for row in alternative[4:]:
        row["http.req.path"] = target
    assert result(logs(*rows, *alternative)) == []
    assert result(logs(*rows), logs(*alternative[2:])) == []
    assert result(logs(*rows), logs(*alternative[3:5])) == []
    # Neighboring requests of different visitors say nothing about this pair.
    alternative[4]["session"] = "different"
    assert result(logs(*rows, *alternative[3:5])) == result(logs(*rows))


def test_visible_reply_must_match_the_raw_tool_and_the_completed_review():
    for changed in ("payload", "params", "tool", "visible", "reply", "status", "query", "trace"):
        raw = history(logs(*hops()))
        trace = review(raw)
        call = raw["tool_calls"][0]
        if changed == "payload":
            call["result"]["data"] += " altered"
        elif changed == "params":
            call["result"]["params"]["limit"] = 7
        elif changed == "tool":
            call["error"] = "failed"
        elif changed == "visible":
            trace["events"][0]["visible_from"] = 1
        elif changed == "reply":
            raw["messages"][1]["content"] = "unverified " + raw["messages"][1]["content"]
        elif changed == "status":
            call["result"]["status"] = "error"
        elif changed == "query":
            raw["messages"][0]["tool_calls"][0]["id"] = "other"
        else:
            trace["state"] = "record_only"
        assert sequences(raw, trace) == []


def test_ambiguous_json_or_wrong_prefix_or_clock():
    rows = hops()
    clash = '{"http.req.id":"other",' + json.dumps(rows[1])[1:]
    assert result(logs(*rows), logs(clash)) == []
    assert result(logs(*rows[:2], "other/server: " + json.dumps(rows[2]), *rows[3:])) == []
    assert result(logs(*rows, start_time="2026-03-01T08:00:01.000001Z")) == []


def two_positives():
    return logs(*hops(), *hops("b", user="second"))


def contrary(gap=MS, duration=MS + 300):
    earlier = hops("c", user="third")[:4]
    when = 3 * MS + 600 + gap
    return [*earlier, *request("cv", when, "GET", PRODUCT, 200, "third", duration)]


def test_third_session_can_veto_even_across_pages_with_missing_or_reordered_markers():
    a = two_positives()
    c = contrary()
    assert len(result(a)) == 2
    assert result(a, logs(*c[:4]), logs(*c[4:])) == []
    assert result(a, logs(*c[4:]), logs(*c[:4])) == []
    assert result(a, logs(*reversed(c))) == []
    assert result(a, logs(*c[:4], c[-1])) == []
    assert result(a, logs(c[-1]), logs(*c[:4])) == []
    assert result(a, logs(c[-1], c[-1]), logs(*c[:4]), logs(c[3])) == []
    assert len(result(a, logs(*c[:4]), logs(*c[4:], pod="frontend-other"))) == 2


@pytest.mark.parametrize(
    "distance,block",
    [(-1, False), (0, True), (5 * MS, True), (6 * MS - 1, True), (6 * MS, False)],
)
def test_completion_only_possible_start_window_includes_one_nanosecond_overlap(distance, block):
    # The displayed duration is exactly 9 ms. Its true duration may be
    # anything from 9 ms through 9,999,999 ns.
    c = contrary(distance, 9 * MS)
    assert bool(result(two_positives(), logs(*c[:4]), logs(c[-1]))) is not block


def test_direct_start_outranks_truncation_and_later_business_calls_are_not_alternatives():
    c = contrary(5 * MS + 1, 9 * MS)
    assert len(result(two_positives(), logs(c[4]), logs(*c[:4], c[-1]))) == 2
    a = two_positives()
    order = request("order", 6 * MS + 100_000, "POST", "/cart/checkout", 200)
    assert len(result(a, logs(*order))) == 2
    assert len(result(a, logs(order[-1]))) == 2
    # A possible overlap with the end of a known cart request rules out
    # that session only. The second session stays independently usable.
    tight = request("tight", 6 * MS, "POST", "/cart/checkout", 200)
    assert len(result(a, logs(tight[-1]))) == 1
    # A request with zero elapsed time must never compete with itself.
    zero = request("other", 0, "POST", "/cart", 302, "third", duration=0)
    assert len(result(a, logs(*zero))) == 2
    assert len(result(a, logs(zero[-1]))) == 2


@pytest.mark.parametrize(
    "extra",
    [
        {"http.resp.headers": {"Location": PRODUCT}},
        {"headers": {"location": [PRODUCT]}},
        {"http.resp.header.Location": PRODUCT},
        {"headers": {"Location": ["/cart", PRODUCT]}},
        {"response": {"headers": {"LOCATION": PRODUCT}}},
        {"headers": [{"name": "Location", "value": PRODUCT}]},
        {"headers": "Location: " + PRODUCT},
        {"http.req.path": PRODUCT},
    ],
)
def test_other_rows_on_one_redirect_cannot_hide_a_conflicting_destination(extra):
    rows = hops("c", user="third")
    marker = {**rows[2], "message": "adding to cart", **extra}
    assert result(two_positives(), logs(*rows), logs(marker)) == []
    assert result(two_positives(), logs(marker), logs(*rows[:4])) == []
    rows[3].update(extra)
    assert result(two_positives(), logs(*rows)) == []


def test_conflicting_target_request_path_and_unrelated_headers():
    rows = hops("c", user="third")
    marker = {**rows[4], "message": "another event", "http.req.path": PRODUCT}
    assert result(two_positives(), logs(marker), logs(*rows)) == []
    rows[3]["headers"] = {"Location": ["/cart"], "Other": "private"}
    rows[0]["headers"] = {"Location": PRODUCT}
    assert len(result(two_positives(), logs(*rows))) == 3


def test_visible_conflict_with_mismatched_archive_still_prevents_a_correction():
    clash = {**hops()[3], "http.resp.status": 500}
    raw = history(two_positives(), logs(clash))
    raw["tool_calls"][1]["result"]["data"] += "!"
    assert sequences(raw, review(raw)) == []


def test_first_hop_tie_uses_timestamps_and_a_later_overlap_only_disqualifies_its_session():
    c = hops("c", user="third")
    same = request("tie", 4 * MS + 600, "GET", PRODUCT, 200, "third")
    later = request("later", 4 * MS + 601, "GET", PRODUCT, 200, "third")
    assert result(two_positives(), logs(*c), logs(*same)) == []
    assert result(logs(*same), two_positives(), logs(*c)) == []
    assert len(result(logs(*later), two_positives(), logs(*c))) == 2


def test_inconsistent_start_cannot_hide_a_completion_only_alternative():
    c = contrary()
    c[4]["timestamp"] = contrary(10 * MS)[4]["timestamp"]
    assert result(two_positives(), logs(*c)) == []
