"""Synthetic paired searches and visible rows. No log retrieval."""

import json
from copy import deepcopy

import pytest
from test_log_funnel import POD, STAMP, page
from test_log_stages import page as zero
from test_trajectory_review import log_trace

from triage import route_counts as rc
from triage.trajectory import review

POST = "POST /cart"
GET = "GET /cart"
START = "2025-12-31T23:58:00Z"
END = "2025-12-31T23:59:00Z"
LINE = {
    "session": "private-user",
    "http.req.id": "private-key",
    "message": "request complete",
    "http.req.method": "POST",
    "http.req.path": "/cart",
    "http.resp.bytes": 0,
    "http.resp.status": 302,
    "http.resp.took_ms": 1,
    "severity": "debug",
    "timestamp": START,
}


def success(label=POST, *, three=False, matched=38, available=29, total=1200, changes=None, term=None, **opts):
    args, data = page(
        include=term or rc.ROUTES[label] + (rc.THREE if three else ""),
        exclude=None,
        matched=matched,
        available=available,
        total=total,
    )
    args.update(start_time=START, end_time=END)
    method, path = label.split()
    if label == "GET /product":
        path += "/MOCK123456"
    fields = {
        **LINE,
        "http.req.id": "private-key-" + label + str(three),
        "http.req.method": method,
        "http.req.path": path,
        "http.resp.took_ms": 109 if three else 1,
        "http.resp.status": 302 if method == "POST" and path == "/cart" else 200,
        **(changes or {}),
    }
    content = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    data = content + "\n" + data.split("\n", 1)[1]
    data = data.replace(
        "-60 (UTC) to now (UTC)\n  Started: 1 minute before end time", f"{START} (UTC) to {END} (UTC)"
    )
    return "success", args | opts, data


def empty(label=POST, *, total=1200, term=None, **opts):
    args, data = zero(
        total=total,
        matched=0,
        pod_name=POD,
        limit=1,
        start_time=START,
        end_time=END,
        filter=term or rc.ROUTES[label] + rc.THREE,
        exclude_filter=None,
    )
    return "no_data", args | opts, data


def create(*pages, why="正常", evidence=None):
    turns = []
    for i, (status, args, data) in enumerate(pages):
        meta = {"tool_name": "fetch_pod_logs", "tool_call_id": str(i)}
        prefix = f"Params used for the tool call: {json.dumps(args)}. The tool call output follows on the next line.\n"
        body = prefix + "tool_call_metadata=" + json.dumps(meta) + ("\n" if status == "success" else "") + data
        turns.append([(status, args, body)])
    raw = log_trace(*turns)
    for i, (_, args, data) in enumerate(pages):
        raw["messages"][2 * i + 1]["name"] = "fetch_pod_logs"
        raw["tool_calls"][i]["result"].update(params=deepcopy(args), data=data)
    report = {
        "not_causes": [{"object": "cartservice", "why": why}],
        "root_causes": [{"object": "currencyservice", "evidence": evidence or []}],
        "unexplained": [],
    }
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(report, ensure_ascii=False)
    return raw


def pairs(*pages):
    raw = create(*pages)
    return rc.pairs(raw, review(raw))


@pytest.mark.parametrize("label", list(rc.ROUTES))
def test_nonempty_pairs_allow_different_source_sizes_without_subtraction(label):
    [pair] = pairs(success(label, three=True, total=600, available=9, matched=10), success(label))
    assert pair["route"] == label and pair["base"]["call"] == 2 and pair["three"]["call"] == 1
    assert pair["base"]["total"] == 1200 and pair["three"]["total"] == 600
    assert pair["base_sample"]["ms"] == 1 and pair["three_sample"]["ms"] == 109
    assert pair["visible_from"] == 3 and pair["window_ns"] == 60 * 10**9


def test_single_hidden_line_is_not_multiple_measurements():
    raw = create(success(), empty(), success(GET), success(GET, three=True))
    t = review(raw)
    before = deepcopy((raw, t))
    a, b = rc.pairs(raw, t)
    assert a["same_search_scope_as_cart"] and a["base_sample"]["also_cart"]
    assert a["three"]["available"] == a["three"]["matched"] == a["three"]["shown"] == 0
    assert a["three_sample"] is None and not b["same_search_scope_as_cart"]
    assert (raw, t) == before
    text = json.dumps([a, b])
    for term in ("private", POD, "http.resp", START, END, STAMP, "MOCK", "[0-9]", "http.req"):
        assert term not in text


@pytest.mark.parametrize(
    "changes",
    [
        {"http.req.path": "/cart/checkout"},
        {"http.req.method": "GET"},
        {"http.req.id": ""},
        {"session": ""},
        {"http.resp.took_ms": True},
        {"http.resp.took_ms": 1.0},
        {"http.resp.took_ms": -1},
        {"http.resp.status": "302"},
        {"http.resp.bytes": False},
        {"message": "request started"},
        {"other": "POST"},
        {"severity": "error"},
        {"timestamp": STAMP},
    ],
)
def test_contradictory_completion_or_bad_identifier(changes):
    assert pairs(success(changes=changes), empty()) == []


@pytest.mark.parametrize(
    "page2",
    [
        empty(GET),
        empty(limit=2),
        empty(term=".*"),
        empty(term=rc.ROUTES[POST] + rc.THREE + "|x"),
        empty(exclude_filter="null"),
        empty(end_time=None),
        empty(start_time="-10"),
        empty(pod_name="frontend-other"),
        success(three=True, changes={"http.resp.took_ms": 1000}),
    ],
)
def test_reject_mismatched_filters_clocks_and_scope(page2):
    assert pairs(success(), page2) == []


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("problem", ["archived", "message", "params", "visible", "duplicate"])
def test_no_partial_replacement_after_tampering(index, problem):
    pages = [success(), empty()]
    if problem == "duplicate":
        assert pairs(*pages, pages[index]) == []
        return
    raw = create(*pages)
    if problem == "archived":
        raw["tool_calls"][index]["result"]["data"] += "x"
    if problem == "params":
        raw["tool_calls"][index]["result"]["params"]["limit"] = True
    if problem == "message":
        raw["messages"][2 * index + 1]["content"] += "x"
    t = review(raw)
    if problem == "visible":
        t["events"][index]["visible_from"] += 1
    assert rc.pairs(raw, t) == []


def test_zero_without_archive_proof_and_non_review_input():
    raw = create(success(), empty())
    raw["tool_calls"][1]["result"].pop("data")
    assert rc.pairs(raw, review(raw)) == []
    raw = create(success(), empty())
    raw["record_only"] = True
    assert rc.pairs(raw, review(raw)) == []
    assert rc.pairs({}, {"state": "abstain"}) == []


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("error", ["call", "result", "exit", "inner_exit"])
def test_faulty_tool_is_not_a_zero_or_a_denominator(index, error):
    raw = create(success(), empty())
    call = raw["tool_calls"][index]
    target = call if error in {"call", "exit"} else call["result"]
    if "exit" in error:
        target["return_code"] = 1
    else:
        target["error"] = "timeout"
    assert rc.pairs(raw, review(raw)) == []


def test_same_request_conflicts_and_broken_history():
    duplicate = {"http.req.id": "fixed"}
    assert pairs(success(changes=duplicate), success(three=True, changes=duplicate)) == []
    both = duplicate | {"http.resp.took_ms": 125}
    assert len(pairs(success(changes=both), success(three=True, changes=both))) == 1
    raw = create(success(), empty())
    raw["messages"].insert(0, None)
    assert rc.pairs(raw, review(raw)) == []
    assert rc.pairs(None, None) == []
