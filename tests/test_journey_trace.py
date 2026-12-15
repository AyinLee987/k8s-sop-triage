"""Tests of the collector, two independent projections, and the grading boundary."""

import json
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest
from test_http_links import task, token

from experiments.business import journey_trace as jt
from experiments.business.overlay import journey_client
from triage import http_check, http_receipts
from triage.http_links import Hop


def sample(number=1, layout="checkout", failure="redirect_get"):
    events, spans = task(number, layout=layout, failure=failure)
    front = []
    receipts = [[] for _ in events]
    for span in spans:
        uid = str(uuid4())
        position = next(i for i, e in enumerate(events) if e["parent_span_id"] == span["parent_span_id"])
        receipts[position].append(http_receipts.digest(uid))
        row = {
            "http.req.id": uid,
            "lab.span": span["span_id"],
            "http.req.method": span["method"],
            "http.req.path": "/product/0PUK6V6EV0" if span["route"] == "/product" else span["route"],
        }
        front.extend(
            [
                {**row, "message": "request started"},
                {
                    **row,
                    "message": "request complete",
                    "http.resp.status": span["code"],
                    "http.resp.took_ms": 1,
                },
            ]
        )
    return {"requests": events, "receipts": receipts}, spans, front


def fixture(*spec):
    clients, spans, logs = zip(*(sample(i, *s) for i, s in enumerate(spec, 1)))
    return list(clients), [span for group in spans for span in group], list(logs)


def test_link_reordered_same_status_and_refuse_a_single_swapped_response():
    raw, spans, logs = fixture(("checkout", "redirect_get"), ("view", "direct_get"))
    tasks = [x["requests"] for x in raw]
    responses = jt.Responses(raw, logs)
    assert all(len(row) == 3 and type(row[-1]) is Hop for row in responses.references)
    joined = http_check.verify(tasks, spans[::-1], responses.receipts, responses.references[::-1])
    assert joined[0][1].failure == "redirect_get" and joined[1][0].failure == "direct_get"
    other = deepcopy(responses.receipts)
    other[0][1][1], other[1][0][0] = other[1][0][0], other[0][1][1]
    with pytest.raises(http_check.Disagreement):
        http_check.verify(tasks, spans, other, responses.references)


def test_two_coherent_errors_need_an_independent_session_record():
    raw, spans, logs = fixture(("view", "direct_get"), ("view", "direct_get"))
    responses = jt.Responses(raw, logs)
    counts = jt._fault_checks([x["requests"] for x in raw], spans, jt._truth(logs), responses)
    assert counts["missing_rejected"] == counts["extra_rejected"] == 2
    assert counts["swaps"]["same_origin"] == {
        "tested": 1,
        "passed_structure_only": 1,
        "passed_receipts_only": 1,
        "passed_cross_check": 0,
        "passed_cross_check_receipts_only": 0,
        "passed_coordinated_swap": 1,
    }


def test_inverted_timing_rejects_a_swap_before_ids_are_compared():
    raw, spans, logs = fixture(("add", "redirect_get"), ("view", "direct_get"))
    responses = jt.Responses(raw, logs)
    counts = jt._fault_checks([x["requests"] for x in raw], spans, jt._truth(logs), responses)
    group = counts["swaps"]["different_origin"]
    assert group["tested"] == group["passed_receipts_only"] == 1
    assert group["passed_coordinated_swap"] == group["passed_structure_only"] == 0


def test_server_projection_must_agree_on_which_302_caused_the_redirect():
    raw, spans, logs = fixture(("add", "redirect_get"), ("add", "redirect_get"))
    responses = jt.Responses(raw, logs)
    tasks = [c["requests"] for c in raw]
    headers = deepcopy(responses.receipts)
    headers[0][1][0], headers[1][1][0] = headers[1][1][0], headers[0][1][0]
    with pytest.raises(http_check.Disagreement):
        http_check.verify(tasks, spans, headers, responses.references)
    for bad in [
        None,
        [],
        responses.references[1:],
        ["malformed"] * len(spans),
        [(False, k, h) for _, k, h in responses.references],
        [(token("other"), k, h) for _, k, h in responses.references],
    ]:
        with pytest.raises(ValueError):
            http_check.verify(tasks, spans, responses.receipts, bad)


def test_per_task_log_key_cannot_change_between_start_and_completion():
    _, _, front = sample()
    front[1]["lab.span"] = token("wrong")
    with pytest.raises(ValueError):
        jt._truth([front])


def test_capture_is_incremental_and_final_snapshot_checked_after_shutdown(tmp_path):
    raw, spans, logs = fixture(("checkout", "redirect_get"))
    sink = jt.Capture(tmp_path)
    data = b"".join(json.dumps(row).encode() + b"\n" for row in reversed(spans))
    sink.path.write_bytes(data)
    joined, _, _, _ = jt._check(sink, raw, logs)
    assert joined[0][1].failure == "redirect_get"
    sink.finish()
    with pytest.raises(RuntimeError):
        sink.take(1, timeout=0)
    sink.path.write_bytes(data + data)
    with pytest.raises(ValueError):
        sink.finish()
    assert sink.take(len(spans)) == spans[::-1]
    sink.path.write_bytes(data)
    with pytest.raises(ValueError):
        sink.take(1, timeout=0)


@pytest.mark.parametrize("bad", [b'{"conflict":true}\n', b"{}", b"{}\n{}\n"])
def test_refuse_partial_or_extra_records(tmp_path, bad):
    sink = jt.Capture(tmp_path)
    sink.path.write_bytes(bad)
    with pytest.raises(ValueError):
        sink.take(1, timeout=0)


def fake_client(ids, events):
    ua = SimpleNamespace()

    def fetch(req):
        values = next(ids)
        return SimpleNamespace(
            headers=SimpleNamespace(getlist=lambda field: values if field == "x-boutique-lab-request" else [])
        )

    def send(method, url, **kwargs):
        assert set(kwargs["headers"]) == {"traceparent"}
        ua._urlopen(None)
        if method == "POST":
            ua._urlopen(None)
        events.append({"method": method, "route": url})
        return kwargs["headers"]["traceparent"]

    ua._urlopen = fetch
    return SimpleNamespace(request=send, client=ua)


def test_client_preserves_redirect_and_hashes_both_headers_in_order():
    keys = [str(uuid4()) for _ in range(3)]
    events = []
    client = fake_client(iter([[s] for s in keys]), events)
    observed = journey_client._instrument(client, events)
    first = client.request("POST", "/cart")
    second = client.request("GET", "/cart")
    assert first != second and first.split("-")[1] == second.split("-")[1]
    assert events[0]["trace_id"] == events[1]["trace_id"]
    assert events[0]["parent_span_id"] != events[1]["parent_span_id"]
    assert observed == [[http_receipts.digest(s) for s in keys[:2]], [http_receipts.digest(keys[-1])]]
    assert not any(s in json.dumps([observed, events]) for s in [*keys, first, second])


@pytest.mark.parametrize("values", [[], [None], ["a"], [str(uuid4())] * 2])
def test_reject_missing_or_multiple_response_ids(values):
    events = []
    client = fake_client(iter([values]), events)
    journey_client._instrument(client, events)
    with pytest.raises(ValueError):
        client.request("GET", "/cart")
    assert not events


def test_no_overwrite_of_a_trace_header_or_coinciding_id(monkeypatch):
    import secrets

    monkeypatch.setattr(secrets, "token_bytes", lambda size: b"x" * size)
    events = []
    client = fake_client(iter([[str(uuid4())]]), events)
    journey_client._instrument(client, events)
    with pytest.raises(ValueError):
        client.request("GET", "/cart", headers={"traceparent": "untrusted"})
    client.request("GET", "/cart")
    with pytest.raises(ValueError):
        client.request("GET", "/cart")
    assert len(events) == 1


def test_no_next_burst_is_left_armed_after_worker_failure(monkeypatch, tmp_path):
    for filename in ("front.log", "events.jsonl"):
        (tmp_path / filename).touch()
    control = tmp_path / "probe.control"

    def fail(*_, trace, capture_headers):
        assert capture_headers
        assert trace and control.read_text().startswith("Jburst ")
        raise RuntimeError("simulated")

    monkeypatch.setattr(jt.j, "_client", fail)
    with pytest.raises(RuntimeError, match="simulated"):
        jt._burst(tmp_path, None, None, None)
    assert not control.exists()


@pytest.mark.parametrize("repeats", [0, False, 11, "4"])
def test_reject_invalid_lab_size_without_build(repeats, tmp_path):
    with pytest.raises(ValueError):
        jt.run(tmp_path, tmp_path, repeats)


def test_reject_missing_or_extra_spans_before_any_verdict():
    raw, spans, logs = fixture(("view", "direct_get"), ("checkout", "redirect_get"))
    tasks = [c["requests"] for c in raw]
    responses = jt.Responses(raw, logs)
    for i, span in enumerate(spans):
        extra = {**span, "span_id": token("retry")}
        for changed in (spans[:i] + spans[i + 1 :], [*spans, extra]):
            with pytest.raises(ValueError):
                http_check.verify(tasks, changed, responses.receipts, responses.references)
