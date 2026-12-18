"""Literal 500 alternatives in synthetic frontend log pages."""

import copy
import json
import re
from itertools import product

import pytest
from test_frontend_failures import SECRET, trace

from scripts.trajectory_review import prepare
from triage import log_status as status
from triage.reviewer import packet
from triage.trajectory import review

Q = "error|Error|warn|500|timeout"
ID = "http.req.id"
CODE = "http.resp.status"
MS = "http.resp.took_ms"
STAMP = "2026-01-01T00:00:00.500Z"


def record(*pages, **params):
    raw = trace(*pages, **({"filter": Q} | params))
    raw["messages"][-1]["content"] = raw["result"] = json.dumps({"root_causes": []})
    return raw


def result(raw):
    return status.inspect(raw, review(raw))


def test_identify_only_the_exclusive_branches_that_stop_matching():
    rows = [
        {ID: "request-500", "message": SECRET},
        {"timestamp": STAMP},
        {"timestamp": STAMP, ID: "500-500"},
        {MS: 500},
        {"message": "upstream HTTP 500"},
        "non-json HTTP 500",
        {"timestamp": STAMP, "severity": "warning"},
        {"nested": {CODE: 500}},
        {"message": "request complete", CODE: 500},
        {"message": "request complete", CODE: "500"},
        {"message": "request complete", CODE: 503, ID: "500", "error": True},
    ]
    raw = record(rows)
    prior = copy.deepcopy(raw)
    view = result(raw)
    assert raw == prior
    [page] = view["pages"]
    assert page == {
        "call": 1,
        "turn": 1,
        "visible_from": 2,
        "shown": 11,
        "http_500": 2,
        "would_remove": 6,
        "timestamp": 1,
        "request_id": 1,
        "both": 1,
        "duration": 1,
        "unclassified": 2,
    }
    focused = re.compile(status.refine(Q), re.IGNORECASE)
    visible = raw["messages"][1]["content"].splitlines()
    assert sum(not focused.search(line) for line in visible) == page["would_remove"]
    text = status.markdown(view)
    assert status.STATUS_PATTERN in text and "无法知道" in text
    for private in (SECRET, STAMP, "request-500", "frontend-abc", Q):
        assert private not in json.dumps(view) + text


def test_do_not_count_duplicate_keys_backslashes_or_other_numeric_hits_as_id_only():
    rows = [
        {ID: "request-500"},
        {ID: "500", "bytes": 500},
        "{" + '"http.req.id":"500","http.req.id":"500"}',
        {"timestamp": STAMP, "message": "note\nwith escapes"},
        {"http.req.id": ["500"]},
        {"message": "request complete", CODE: 500.0},
    ]
    [page] = result(record(rows))["pages"]
    assert page["unclassified"] == 5 and page["request_id"] == 1 and page["http_500"] == 0


@pytest.mark.parametrize(
    "query",
    [
        "500",
        "status|500",
        "error|5000",
        "500|500|error",
        "500|err|",
        "500 |err",
        "(warn|500)",
        "500|.*",
        "500|(?i:error)",
        "err|500|user-text",
        "500|checkout",
        "500|ＥＲＲ",
        5,
        None,
        [],
        {},
    ],
)
def test_only_plain_known_alternatives_are_candidates(query):
    assert status.refine(query) is None
    assert result(record([{ID: "500"}], filter=query)) is None


@pytest.mark.parametrize(
    "args",
    [
        {"namespace": "other"},
        {"pod_name": "cartservice-abc"},
        {"container": "istio-proxy"},
        {"previous": True},
        {"limit": -1},
        {"extra": SECRET},
        {"status": "no_data"},
        {"status": "error"},
    ],
)
def test_ignore_other_sources_and_rejected_calls(args):
    assert not result(record([{ID: "500"}], **args))


def test_no_metadata_only_match_no_note_or_automatic_rewrite():
    assert not result(record([{"message": "upstream 500"}, {CODE: 500}, {ID: "500", "level": "error"}]))
    assert not status.markdown(None)
    raw = record([{ID: "500"}])
    raw["messages"][1]["content"] = "no actual match"
    assert not result(raw)  # no hidden data field is used


def test_assistant_visibility_before_call_number_and_abstention_policy():
    raw = record([{ID: "500"}], [{"timestamp": STAMP}])
    raw["tool_calls"].reverse()
    raw["messages"][-1]["content"] = raw["result"] = "malformed"
    assert [(p["call"], p["visible_from"]) for p in result(raw)["pages"]] == [(2, 2), (1, 3)]
    altered = review(raw)
    altered["events"][0]["target"] = 100
    assert not status.inspect(raw, altered)
    assert not result({**raw, "error": "failed"})
    assert not result({**raw, "record_only": True})
    raw["messages"].pop(1)
    assert not result(raw)


def test_only_local_side_note_is_new(tmp_path):
    raw = record([{"timestamp": STAMP}])
    src, out = tmp_path / "trace.json", tmp_path / "batch"
    src.write_text(json.dumps(raw), encoding="utf8")
    result = prepare(src, out)
    assert result["status_notes"] == 1 and result["baseline_edits"] == 0
    [task] = (out / "packets").glob("*.json")
    assert json.loads(task.read_bytes()) == packet(review(raw), task.stem)
    assert status.STATUS_PATTERN in (out / "local/status.md").read_text(encoding="utf8")
    assert json.loads(src.read_bytes()) == raw


@pytest.mark.parametrize("key", ["timestamp", ID, MS])
@pytest.mark.parametrize("number", ["5e2", "5.0e+2", "5.00E2", "50e1"])
def test_converting_a_number_must_not_borrow_a_literal_hit_from_the_message(key, number):
    line = '{"' + key + '":' + number + ',"message":"upstream 500"}'
    [page] = result(record([{ID: "request-500"}, line]))["pages"]
    assert page["would_remove"] == 2 and page["unclassified"] == 1
    assert page["request_id"] == 1 and page["timestamp"] == page["duration"] == 0


@pytest.mark.parametrize("number", ["500e-1", "500.25", "5.500e+2", "500"])
def test_keep_exclusive_hits_in_the_original_spelling_of_a_duration(number):
    line = '{"' + MS + '":' + number + "}"
    [page] = result(record([{ID: "request-500"}, line]))["pages"]
    assert page["duration"] == 1 and page["unclassified"] == 0


def test_numeric_spelling_cannot_suppress_a_second_hit_or_relax_unique_keys():
    rows = [
        {ID: "request-500"},
        '{"http.req.id":"request-500","http.resp.took_ms":500e-1}',
        '{"http.resp.took_ms":5e2,"http.resp.took_ms":500.5}',
        '{"http.resp.took_ms":5e2,"http.req.id":"request-500"}',
    ]
    [page] = result(record(rows))["pages"]
    assert page["request_id"] == 2 and page["unclassified"] == 2 and page["duration"] == 0


def test_numeric_lexemes_are_compared_verbatim_even_at_float_range_limits():
    # The expected field depends only on which token contains the substring.
    bases = ["5", "50", "500", "5.00", "500.000", "0.500", "0.005", "5.500", "10", "3.50001"]
    powers = ["", "e+1", "e+2", "e2", "E+3", "E5", "E-2", "e-1", "e-2", "e500", "e-500"]
    positions = {"timestamp": "timestamp", ID: "request_id", MS: "duration"}
    seen = 0
    for key, base, power, message in product(positions, bases, powers, ["x", "500", "x500y", "500500"]):
        number = base + power
        if "500" not in number and "500" not in message:
            continue
        text = '{"' + key + '":' + number + ',"message":"' + message + '"}'
        expected = "unclassified" if "500" in message else positions[key]
        assert status._attribute(text, json.loads(text)) == expected
        seen += 1
    assert seen == 1185
