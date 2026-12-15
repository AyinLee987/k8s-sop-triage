"""Visible frontend failures on synthetic Holmes pages. Never read an incident record."""

import copy
import json

import pytest
from test_log_coverage import page, record

from triage.trajectory import review
from triage.visible_failures import inspect

POD = "frontend-exp-01234"
REQ = "http.req.id"
CODE = "http.resp.status"
PATH = "http.req.path"
METHOD = "http.req.method"
MS = "http.resp.took_ms"
STAMP = "2026-01-02T14:01:00."
FACT = {
    "call": 1,
    "visible_from": 2,
    "shown": 2,
    "omitted": 0,
    "http_500": 1,
    "other_5xx": 0,
    "paired_errors": 1,
}


def pair(req="synthetic-id", **changes):
    base = {REQ: req, METHOD: "GET", PATH: "/", "session": "private-browser"}
    failed = {
        **base,
        "message": "request error",
        "error": "private detail",
        "severity": "error",
        "timestamp": STAMP + "041Z",
    }
    done = {
        **base,
        "message": "request complete",
        CODE: 500,
        MS: 12,
        "timestamp": STAMP + "042Z",
        **changes,
    }
    return failed, done


def logs(*rows, **opts):
    return page(
        *(r if isinstance(r, str) else json.dumps(r) for r in rows),
        **({"pod_name": POD} | opts),
    )


def check(*pages):
    raw = record(*([p] for p in pages), obj="frontend")
    return inspect(raw, review(raw))


def test_show_a_single_failure_even_on_a_full_page_and_keep_5xx_distinct():
    err, done = pair()
    assert check(logs(err, done)) == [FACT]
    assert check(logs(done, err, done, err, omitted=1_000)) == [{**FACT, "shown": 4, "omitted": 1000}]
    more = pair("second", **{CODE: 503, PATH: "/product/OLJCESPC7Z"})[1]
    assert check(logs(err, {**done, CODE: "500"}, more)) == [{**FACT, "shown": 3, "other_5xx": 1}]
    assert check(logs(more)) == [{**FACT, "shown": 1, "other_5xx": 1, "http_500": 0, "paired_errors": 0}]


def test_call_ids_not_payload_order_or_other_pages_supply_the_pair():
    err, done = pair()
    raw = record([logs(err), logs(done)], [logs(err, done)], obj="frontend")
    raw["tool_calls"].reverse()
    raw["tool_calls"][2]["result"]["data"] = logs(err, done)[1]
    raw["conversation_history"] = raw.pop("messages")
    raw["analysis"] = raw.pop("result")
    original = copy.deepcopy(raw)
    assert inspect(raw, review(raw)) == [
        {**FACT, "call": 2, "shown": 1, "paired_errors": 0},
        {**FACT, "visible_from": 3},
    ]
    assert raw == original


def test_visible_envelope_must_match_the_request_and_tool_id():
    args, text = logs(*pair())
    meta = {"tool_name": "fetch_pod_logs", "tool_call_id": "internal-call-0"}
    wrapped = (
        f"Params used for the tool call: {json.dumps(args)}. The tool call output follows on the next line.\n"
        f"tool_call_metadata={json.dumps(meta)}\n{text}"
    )
    assert check((args, wrapped.replace("\n", "\r\n"))) == [FACT]
    for bad in (wrapped.replace(POD, "other", 1), wrapped.replace("internal-call-0", "other")):
        assert not check((args, bad))
    raw = record([(args, wrapped)], obj="frontend")
    trace = review(raw)
    trace["events"][0]["visible_from"] += 1
    assert not inspect(raw, trace)
    raw["tool_calls"][0]["result"]["status"] = "no_data"
    assert not inspect(raw, review(raw))


@pytest.mark.parametrize(
    "bad",
    [
        {REQ: ""},
        {REQ: " "},
        {REQ: "space here"},
        {REQ: 42},
        {METHOD: "POST"},
        {PATH: "/cart/checkout"},
        {PATH: "/product/arbitrary"},
        {PATH: "/_healthz"},
        {CODE: 200},
        {CODE: 500.0},
        {CODE: "500 "},
        {CODE: 600},
        {MS: None},
        {MS: -1},
        {"timestamp": "missing"},
        {"session": None},
        {"session": "b05e0001-test"},
        {"session": "x-readiness-probe"},
        {"session": "00000000-0000-4000-8000-00000000a002"},
        {"container_name": "log-shipper"},
    ],
)
def test_untrusted_completion_cannot_supply_a_counterexample(bad):
    assert not check(logs(pair(**bad)[1]))


@pytest.mark.parametrize(
    "change",
    [
        {"session": "other"},
        {CODE: 200},
        {CODE: 502},
        {CODE: 500.0},
        {PATH: "/cart"},
        {MS: 13},
        {"timestamp": STAMP + "040Z"},
    ],
)
def test_same_id_conflict_withdraws_evidence_even_on_a_different_page(change):
    err, done = pair()
    assert not check(logs(err, done), logs({**done, **change}))
    assert not check(logs({**done, **change}, err, done))


def test_conflict_is_local_to_that_id_and_duplicate_keys_poison_all_affected_ids():
    err, done = pair()
    assert not check(logs(err, done), logs(done, pod_name="frontend-other"))
    assert not check(logs(err, done), logs({**err, "error": "changed"}))
    duplicate = '{"http.req.id":"second",' + json.dumps(done)[1:]
    assert not check(logs(err, done, pair("second")[1]), logs(duplicate))
    assert check(logs(err, done), logs(pair("other")[1], pair("other", **{CODE: 200})[1])) == [FACT]


@pytest.mark.parametrize(
    "change",
    [
        {REQ: "other"},
        {"timestamp": STAMP + "042000001Z"},
        {"timestamp": STAMP + "029Z"},
        {"severity": "warning"},
        {"level": "info"},
        {"error": ""},
        {"error": []},
        {CODE: "503"},
        {"message": "debug"},
    ],
)
def test_completion_is_not_proof_of_a_related_error_line(change):
    err, done = pair()
    assert check(logs({**err, **change}, done)) == [{**FACT, "paired_errors": 0}]


def test_floor_to_whole_milliseconds_and_exact_pod_prefix():
    err, done = pair()
    err["timestamp"] = STAMP + "029000001Z"
    err["level"] = err.pop("severity").upper()
    assert check(logs(*(f"{POD}/server: " + json.dumps(r) for r in [err, done]))) == [FACT]
    assert not check(logs(f"{POD}/sidecar: " + json.dumps(done)))


def test_no_string_search_or_nested_object_recovery():
    err, done = pair()
    assert not check(
        logs(
            {"message": json.dumps(done)},
            {"message": "request complete", "nested": done},
            {**done, CODE: 200, "error": json.dumps(err), "timestamp": STAMP + "500Z"},
            "upstream returned HTTP 500",
            "prefix " + json.dumps(done),
            json.dumps(done)[:-1],
        )
    )


@pytest.mark.parametrize(
    "change",
    [
        {"container_name": "sidecar"},
        {"all_containers": True},
        {"previous": True},
        {"namespace": "other"},
        {"pod_name": "not-frontend"},
        {"limit": 1},
    ],
)
def test_wrong_source_or_display_limit(change):
    assert not check(logs(*pair(), **change))


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("- Pod: " + POD, "- Pod: frontend-other"),
        ("- Pod:", "- Container(s): Multiple containers\n- Pod:"),
        ("- Pod:", "- Log source: Previous only\n- Pod:"),
        ("- Namespace: boutique", "- Namespace: other"),
        ("Display:", "Display: garbage\nDisplay:"),
        ("latest 2", "latest 1"),
        ("2 omitted", "1 omitted"),
        ("before filtering: 4", "before filtering: 3"),
    ],
)
def test_a_clipped_or_contradictory_footer_is_not_a_display_limit(old, new):
    args, text = logs(*pair(), omitted=2)
    assert not check((args, text.replace(old, new)))
    assert not check((args, text[:-1]))
    assert not check((args, text.split("=" * 80)[0]))
