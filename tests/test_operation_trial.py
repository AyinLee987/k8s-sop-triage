"""Compare one, two and three independent projections of synthetic requests."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_http_partial import ORDER, VIEW
from test_journey_trace import fixture

from experiments.business import journey_trace as jt
from experiments.business import operation_trial as lab
from experiments.business.overlay import journey_client
from triage import http_check, operation_log


def setup_batch(spec=(ORDER, VIEW, VIEW)):
    raw, spans, logs = fixture(*spec)
    parents = {s["span_id"]: s["parent_span_id"] for s in spans}
    for group in logs:
        for row in group:
            if row["message"] == "request complete":
                row["lab.operation"] = parents[row["lab.span"]]
    return raw, spans, logs


def test_same_client_without_a_low_level_transport_or_header_capture():
    events = []

    def send(method, url, headers):
        assert list(headers) == ["traceparent"]
        events.append({"method": method, "route": url})
        return headers["traceparent"]

    # Deliberately lacks a client._urlopen method.
    client = SimpleNamespace(request=send)
    assert journey_client._instrument(client, events, capture_headers=False) is None
    a = client.request("GET", "/cart")
    b = client.request("POST", "/cart")
    assert a != b and a.split("-")[1] == b.split("-")[1]
    assert events[0]["parent_span_id"] != events[1]["parent_span_id"]


@pytest.mark.parametrize("mode", lab._MODES)
def test_no_implicit_response_or_trace_dependency(mode):
    raw, spans, logs = setup_batch()
    if mode == "single":
        for r in raw:
            del r["receipts"]
    if mode != "traced":
        for group in logs:
            for row in group:
                del row["lab.span"]
    capture = SimpleNamespace(take=lambda count: spans[::-1]) if mode == "traced" else None
    saved = deepcopy((raw, spans, logs))
    groups, data = lab._check(raw, logs, mode, capture)
    assert groups[0][1].failure == "redirect_get"
    assert groups[1][0].failure == "direct_get"
    scores = lab._alter(*data)
    assert saved == (raw, spans, logs)
    assert scores["missing_rejected"] == 6
    same = scores["exchanges"]["same"]
    different = scores["exchanges"]["different"]
    assert same["pairs"] == same["single_accepted"] == 1
    assert different["pairs"] == different["single_accepted"] == 2
    if mode != "single":
        for group in (same, different):
            assert group["paired_log"] == group["paired_client"] == 0
            assert group["paired_both"] == group["pairs"]
    if mode == "traced":
        for group in (same, different):
            assert group["traced_1"] == group["traced_2"] == 0
        assert same["traced_3"] == same["two_without_log"] == 1
        assert different["traced_3"] == different["two_without_log"] == 0
    assert spans[0]["span_id"] not in json.dumps(scores)


def test_reject_label_swaps_despite_a_coherent_trace_and_response_stream():
    raw, spans, logs = setup_batch((VIEW, VIEW))
    tasks, entries, truth = lab._evidence(raw, logs)
    rs = jt.Responses(raw, logs)
    a, b = [r[0][0] for r in rs.receipts]
    changed = lab._swapped_spans((spans, rs.references), a, b)
    wrong_receipts = [[[b]], [[a]]]
    assert http_check.verify(tasks, changed, wrong_receipts, rs.references)
    assert lab._grade(operation_log.corroborate(tasks, entries, rs.receipts), entries, truth)
    with pytest.raises(ValueError):
        http_check.verify(tasks, changed, wrong_receipts, rs.references, operations=entries)


def test_request_completion_is_the_only_event_with_the_new_field():
    raw, _, logs = setup_batch()
    logs[0][0]["lab.operation"] = "private"
    with pytest.raises(ValueError):
        lab._check(raw, logs, "paired", None)


def test_single_mode_refuses_contamination_from_a_response_capture():
    raw, _, logs = setup_batch()
    with pytest.raises(ValueError):
        lab._check(raw, logs, "single", None)


@pytest.mark.parametrize(
    ("mode", "repeats"), [("unexpected", 1), ("single", 0), ("paired", True), ("traced", 11)]
)
def test_invalid_options_stop_before_building(mode, repeats, tmp_path):
    with pytest.raises(ValueError):
        lab.run(tmp_path, tmp_path, repeats, mode)
