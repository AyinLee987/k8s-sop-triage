"""Synthetic Holmes messages only. All identifiers and timestamps are disposable."""

import datetime as dt
import json
from copy import deepcopy

import pytest

from scripts import checkout_intervals as cli
from triage.checkout_intervals import analyze


def order(seq=1, when=0, gap=0):
    def line(ms, message, payment=False, **kw):
        stamp = 1700000000000 + when + ms
        clock = {"time": stamp} if payment else {
            "timestamp": dt.datetime.fromtimestamp(stamp / 1000, dt.timezone.utc).isoformat().replace("+00:00", "Z")}
        return {"message": message, **clock, **kw}

    session = f"private-session-{seq}"
    req = {"http.req.id": f"private-id-{seq}", "session": session, "http.req.method": "POST",
           "http.req.path": "/cart/checkout"}
    return {
        "frontend": [
            line(10, "placing order", **req), line(20 + gap, "order placed", **req),
            line(22 + gap, "request complete", **req, **{"http.resp.took_ms": 22 + gap, "http.resp.status": 200}),
        ],
        "checkoutservice": [
            line(11, f'[PlaceOrder] user_id="{session}"'),
            line(16 + gap, "payment went through (transaction_id: private-transaction)"),
            line(19 + gap, "order confirmation email sent to private-address"),
        ],
        "shippingservice": [
            line(12, "[GetQuote] received request"), line(13, "[GetQuote] completed request"),
            line(17 + gap, "[ShipOrder] received request"), line(18 + gap, "[ShipOrder] completed request"),
        ],
        "paymentservice": [
            line(14 + gap, "PaymentService#Charge invoked with request private-body", True),
            line(15 + gap, "Transaction processed: private-result", True),
        ],
    }


def trace(*orders, filtered=(), extras=()):
    pages = [(svc, [row for o in orders for row in o[svc]]) for svc in orders[0]]
    requests, responses, calls = [], [], []
    for i, (svc, rows) in enumerate(pages + list(extras), 1):
        token, tool = f"private-tool-{i}", "fetch_pod_logs"
        params = {"namespace": "boutique", "pod_name": svc + "-private-pod"}
        if i in filtered:
            params["exclude_filter"] = "null"
        requests.append({"id": token, "function": {"name": tool, "arguments": json.dumps(params)}})
        prefix = params["pod_name"] + "/server: " if svc == "shippingservice" else ""
        body = "\n".join(prefix + json.dumps(r) for r in rows) or "no relevant rows"
        responses.append({"role": "tool", "tool_call_id": token, "name": tool, "content": body})
        calls.append({"tool_name": tool, "tool_call_id": token, "result": {"status": "success", "data": "unused"}})
    return {"messages": [{"role": "assistant", "tool_calls": requests}, *reversed(responses),
                         {"role": "assistant", "content": "private-report"}],
            "tool_calls": calls, "result": "private-report"}


def test_relative_timings_are_scoped_to_original_calls_and_redacted():
    r = trace(order(), order(2, 4000, 200))
    before = deepcopy(r)
    result = analyze(r)
    assert r == before
    assert result["state"] == "observed" and result["rpc_linked"] is False
    assert len(result["samples"]) == 2
    slow = result["samples"][1]
    assert [slow[k + "_call"] for k in ("frontend", "checkout", "shipping", "payment")] == [1, 2, 3, 4]
    assert slow["placing_to_placed_ms"] == 210 and slow["http_ms"] == 222
    assert slow["session_candidate_ms"] == {"start_to_paid": 205, "paid_to_confirm": 3}
    assert slow["shipping_time_candidate_ms"] == {"quote": 1, "quote_done_to_ship": 204, "ship": 1}
    assert slow["payment_time_candidate_ms"] == {"charge": 1}
    assert slow["cross_clock_candidate_ms"] == {"start_to_quote": 1, "quote_done_to_charge": 201}
    pair, = result["controls"]
    assert pair["calls"] == [1, 2, 3] and pair["span_ms"] == 4000
    assert pair["below_180ms"]["median_ms"]["quote_done_to_ship"] == 4
    assert pair["at_least_180ms"]["median_ms"]["quote_done_to_ship"] == 204
    assert all(v not in json.dumps(result) for v in ("private", "2023-", "1700000000", "processed", "GetQuote"))


def test_filtered_pages_and_repeated_reads():
    raw = order()
    result = analyze(trace(raw, filtered=(1, 2), extras=list(raw.items())))
    sample, = result["samples"]
    assert not sample["filtered_calls"] and sample["frontend_call"] == 5 and sample["checkout_call"] == 6
    r = trace(raw, filtered=(3,))
    assert analyze(r)["samples"][0]["filtered_calls"] == [3]
    strict, = analyze(r, unfiltered_only=True)["samples"]
    assert "checkout_call" in strict and strict["unresolved"] == "shipping_missing_or_ambiguous"


def _bound_page(raw, number):
    """The replies are deliberately in reverse request order."""
    call = raw["tool_calls"][number - 1]
    token = call["tool_call_id"]
    message = next(m for m in raw["messages"] if m.get("tool_call_id") == token)
    request = next(q for q in raw["messages"][0]["tool_calls"] if q["id"] == token)
    args = request["function"]["arguments"]
    meta = {"tool_name": call["tool_name"], "tool_call_id": token}
    call["result"].update(params=json.loads(args), data=message["content"])
    message["content"] = (
        f"Params used for the tool call: {args}. The tool call output follows on the next line.\n"
        f"tool_call_metadata={json.dumps(meta)}\n{message['content']}"
    )
    return {"message": message, "call": call, "result": call["result"]}


@pytest.mark.parametrize("level", ["message", "call", "result"])
@pytest.mark.parametrize("problem", [
    {"error": "private-failure"}, {"error": 0}, {"return_code": 1},
    {"return_code": False}, {"return_code": 0.0}, {"return_code": "0"},
])
def test_failed_shipping_page_cannot_supply_a_fast_slow_control(level, problem):
    raw = trace(order(), order(2, 4000, 200))
    entries = _bound_page(raw, 3)
    for entry in entries.values():
        entry.update(status="success", return_code=0, error=False)
    assert analyze(raw)["controls"][0]["calls"] == [1, 2, 3]
    entries[level].update(problem)
    result = analyze(raw)
    assert result["discarded_calls"] == [3] and not result["controls"]
    assert len(result["samples"]) == 2
    for sample in result["samples"]:
        assert sample["checkout_call"] == 2 and sample["unresolved"] == "shipping_missing_or_ambiguous"
        assert "shipping_call" not in sample and "payment_call" not in sample
    assert "private" not in json.dumps(result)


@pytest.mark.parametrize("level", ["message", "call"])
@pytest.mark.parametrize("status", ["success", "no_data", "error", "unknown", None, False, [], {}])
def test_only_consistent_frontend_status_authorizes_a_sample(level, status):
    raw = trace(order())
    _bound_page(raw, 1)[level].update(status=status, return_code=None, error="")
    result = analyze(raw)
    if status == "success":
        assert result["samples"][0]["payment_call"] == 4 and not result["discarded_calls"]
    else:
        assert result["state"] == "no_complete_checkout" and result["discarded_calls"] == [1]
        assert not result["samples"]


@pytest.mark.parametrize("status", ["no_data", "error", None, False, {}, []])
def test_successful_outer_status_cannot_upgrade_an_unsuccessful_result(status):
    raw = trace(order())
    page = _bound_page(raw, 1)
    page["message"]["status"] = page["call"]["status"] = "success"
    page["result"]["status"] = status
    result = analyze(raw)
    assert result["state"] == ("no_complete_checkout" if status in ("error", "no_data") else "abstain")
    assert not result["samples"] and not result["controls"]


@pytest.mark.parametrize("defect", ["id", "echo", "saved", "status"])
def test_bad_repeat_cannot_be_hidden_by_a_clean_read_even_in_unfiltered_mode(defect):
    o = order()
    raw = trace(o, filtered=(5,), extras=[("paymentservice", o["paymentservice"])])
    page = _bound_page(raw, 5)
    assert analyze(raw, unfiltered_only=True)["samples"][0]["payment_call"] == 4
    msg = page["message"]
    if defect == "id":
        msg["content"] = msg["content"].replace("private-tool-5", "private-tool-4", 1)
    elif defect == "echo":
        msg["content"] = msg["content"].replace("boutique", "other", 1)
    elif defect == "saved":
        page["result"]["params"]["namespace"] = "other"
    else:
        msg["status"] = "error"
    result = analyze(raw, unfiltered_only=True)
    sample, = result["samples"]
    assert result["discarded_calls"] == [5] and sample["shipping_call"] == 3
    assert "payment_call" not in sample and sample["unresolved"] == "payment_missing_or_ambiguous"


@pytest.mark.parametrize("key,value", [
    ("http.resp.status", 500), ("http.resp.status", 400), ("http.resp.took_ms", float("nan")),
    ("http.resp.took_ms", True), ("http.resp.took_ms", 3), ("session", "other"),
    ("http.req.path", "/cart"), ("http.req.method", "GET"), ("http.req.id", ""),
])
def test_not_a_complete_successful_request(key, value):
    o = order()
    o["frontend"][-1][key] = value
    assert analyze(trace(o))["state"] == "no_complete_checkout"


def test_duplicate_or_unknown_call_reference_and_hidden_tool_body():
    r = trace(order())
    r["messages"][-2]["tool_call_id"] = "unknown"
    assert analyze(r)["state"] == "abstain"
    r = trace(order())
    response = r["messages"][-2]
    r["tool_calls"][0]["result"]["data"] = response["content"]
    response["content"] = "not visible"
    assert analyze(r)["samples"] == []


@pytest.mark.parametrize("service,missing", [
    ("checkoutservice", "checkout_call"), ("shippingservice", "shipping_call"),
    ("paymentservice", "payment_call"),
])
def test_partial_page_and_duplicate_retry_cannot_be_joined(service, missing):
    o = order()
    popped = o[service].pop()
    sample, = analyze(trace(o, extras=[(service, [popped])]))["samples"]
    assert missing not in sample
    o[service].extend([popped, popped])
    sample, = analyze(trace(o))["samples"]
    assert missing not in sample
    assert "placing_to_placed_ms" in sample


def test_concurrent_enclosing_request_session_mismatch_and_clock_skew():
    o = order()
    r = trace(o, extras=[("frontend", order(2, -5, 200)["frontend"])])
    samples = analyze(r)["samples"]
    assert len(samples) == 2 and all("checkout_call" not in s for s in samples)
    assert all(s["unresolved"] == "frontend_overlap" for s in samples)
    o["checkoutservice"][0]["message"] = '[PlaceOrder] user_id="different"'
    assert "checkout_call" not in analyze(trace(o))["samples"][0]
    o = order()
    o["paymentservice"][1]["time"] -= 2
    assert "payment_call" not in analyze(trace(o))["samples"][0]


def test_submillisecond_charge_and_explicit_retry():
    o = order()
    o["paymentservice"][1]["time"] -= 1
    sample, = analyze(trace(o))["samples"]
    assert sample["payment_time_candidate_ms"]["charge"] == 0
    o["checkoutservice"].append({"message": "retrying", "timestamp": o["checkoutservice"][1]["timestamp"]})
    assert analyze(trace(o))["samples"][0]["unresolved"] == "checkout_missing_or_ambiguous"


@pytest.mark.parametrize("kwargs", [{"namespace": "elsewhere"}, {"previous": True}, {"container": "log-shipper"}])
def test_different_scope_or_previous_container_cannot_support_candidate(kwargs):
    r = trace(order())
    call = r["messages"][0]["tool_calls"][1]["function"]
    call["arguments"] = {**json.loads(call["arguments"]), **kwargs}
    sample, = analyze(r)["samples"]
    assert "checkout_call" not in sample


def test_another_pod_or_malformed_log_blocks_ambiguous_join():
    o = order()
    r = trace(o, extras=[("shippingservice", o["shippingservice"])])
    call = r["messages"][0]["tool_calls"][-1]
    call["function"]["arguments"] = call["function"]["arguments"].replace("private-pod", "replica")
    r["messages"][1]["content"] = r["messages"][1]["content"].replace("private-pod", "replica")
    assert "shipping_call" not in analyze(r)["samples"][0]
    r = trace(o)
    r["messages"][2]["content"] += '\n{"timestamp":'
    result = analyze(r)
    assert result["discarded_calls"] == [3] and "shipping_call" not in result["samples"][0]


def test_controls_require_same_pages_and_close_time():
    late = order(2, 30001, 200)
    assert not analyze(trace(order(), late))["controls"]
    assert not analyze(trace(order(), extras=list(order(2, 2000, 200).items())))["controls"]
    pair, = analyze(trace(order(gap=157), order(2, 30000, 158), filtered=(1,)))["controls"]
    assert pair["below_180ms"]["n"] == pair["at_least_180ms"]["n"] == 1
    assert pair["filtered_calls"] == [1]


def test_cli_only_reads_selected_name_and_never_echoes_input(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "DEFAULT", tmp_path)
    with pytest.raises(SystemExit):
        cli.main(["--run", "unknown"])
    capsys.readouterr()
    path = tmp_path / (cli.RUNS[0] + ".json")
    path.write_text(json.dumps(trace(order())), encoding="utf-8")
    assert cli.main(["--run", cli.RUNS[0]]) == 0
    data = json.loads(capsys.readouterr().out)[cli.RUNS[0]]
    assert "samples" not in data and data["counts"]["payment"] == 1
    assert cli.main([]) == 2
    path.write_text("private-invalid", encoding="utf-8")
    assert cli.main(["--run", cli.RUNS[0]]) == 2
    err = capsys.readouterr().err
    assert "private" not in err and str(tmp_path) not in err
