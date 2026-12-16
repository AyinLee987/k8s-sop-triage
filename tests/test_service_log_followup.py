"""Observation timing and scope checks on generated log responses only."""

import json
from copy import deepcopy

import pytest
from test_cart_reply_guards import _page, _raw, example
from test_endpoint_overlap_review import sequence
from test_log_funnel import POD
from test_log_stages import page as empty_page
from test_log_stages import record
from test_service_followup import _measured

from scripts import service_followup
from triage import service_log_followup as logs
from triage import trajectory

_SHIP = "shippingservice-private-1"
_PAY = "paymentservice-private-1"


def _server(pod):
    row = {"message": "[GetQuote] received request", "timestamp": "2026-01-02T14:01:10Z", "severity": "info"}
    if pod == _PAY:
        row = {
            "hostname": pod,
            "pid": 3,
            "severity": "info",
            "time": 1700000000000,
            "name": "paymentservice-server",
            "message": "PaymentService#Charge invoked with request private-transaction",
        }
    return row


def _linked(raw):
    # The fixture includes a leading newline inside its tool envelope.
    raw["tool_calls"][0]["result"]["data"] = "\n" + raw["tool_calls"][0]["result"]["data"]
    return raw


def _source(pod, *rows):
    params, body = _page(*rows)
    return _linked(_raw(({**params, "pod_name": pod}, body.replace(POD, pod))))


def _read(raw):
    original = deepcopy(raw)
    [row] = logs.inspect(raw, trajectory.review(raw), 1)
    assert raw == original
    assert all(
        s not in json.dumps(row)
        for s in ("private", "tool_call_id", "spec.", "request error", "frontend-", "2026-")
    )
    return row


@pytest.mark.parametrize("pod", [_SHIP, _PAY])
def test_count_only_literal_markers_of_the_verified_service(pod):
    item = _server(pod)
    other = _server(_SHIP if pod == _PAY else _PAY)
    close = (
        {"message": "Transaction processed: private", "name": "paymentservice-charge"}
        if pod == _PAY
        else {"message": "[GetQuote] completed request"}
    )
    raw = _source(pod, item, "not json", other, {**item, **close})
    row = _read(raw)
    assert row["state"] == "checked" and row["shown"] == 4
    keys = ("charge_invoked", "transaction_processed") if pod == _PAY else ("quote_received", "quote_completed")
    assert row["markers"] == {keys[0]: 1, keys[1]: 1, "other": 2}
    assert logs.summary([row])["markers"] == row["markers"]


@pytest.mark.parametrize("pod", [_SHIP, _PAY])
@pytest.mark.parametrize(
    "field,value",
    [
        ("container", "wrong"),
        ("pod", "wrong"),
        ("namespace", "elsewhere"),
        ("pod_name", None),
        ("severity", "error"),
        ("hostname", "other"),
        ("level", "trace"),
        ("message", "private [GetQuote] received request"),
    ],
)
def test_corresponding_log_source_and_exact_message_are_required(pod, field, value):
    row = _read(_source(pod, {**_server(pod), field: value}))
    assert row["markers"] == {"other": 1}


@pytest.mark.parametrize(
    "field,value", [("pid", True), ("pid", -2), ("name", "other"), ("time", 123), ("timestamp", None)]
)
def test_payment_format_requires_clock_process_and_emitter(field, value):
    assert _read(_source(_PAY, {**_server(_PAY), field: value}))["markers"] == {"other": 1}


def _none(**kwargs):
    params, text = empty_page(**kwargs)
    raw = record((params, text))
    raw["tool_calls"][0]["result"]["data"] = text
    return raw


@pytest.mark.parametrize("matched,stage", [(0, "include"), (1, "time")])
def test_explicit_empty_result_is_not_a_missing_page(matched, stage):
    raw = _none(matched=matched)
    row = _read(raw)
    assert row["state"] == "empty" and row["stage"] == stage
    assert logs.summary([row])["empty_stage"] == {stage: 1}
    assert "cart" not in row and "markers" not in row


@pytest.mark.parametrize("empty", [True, False])
@pytest.mark.parametrize("defect", ["echo", "archive", "client", "reply", "missing_params", "bare"])
def test_inconsistent_page_remains_counted_but_cannot_supply_evidence(defect, empty):
    raw = _none() if empty else _linked(example())
    reply = raw["messages"][1]
    call = raw["tool_calls"][0]
    if defect == "echo":
        reply["content"] = reply["content"].replace("boutique", "other", 1)
    elif defect == "missing_params":
        del call["result"]["params"]
    elif defect == "bare":
        reply["content"] = call["result"]["data"]
    elif defect == "archive":
        call["result"]["data"] += "private"
    elif defect == "client":
        call["result"]["tool_call_id"] = "private-alternate"
    else:
        reply["images"] = ["private"]
    row = _read(raw)
    assert row == {"state": "unverified", "turn": 1, "call": 1, "visible_from": 2}


def test_log_read_at_evidence_turn_is_included_and_prior_one_is_not():
    raw = sequence("same_decision")
    next_read = _linked(example())
    q, r = next_read["messages"][:2]
    c = next_read["tool_calls"][0]
    cid = "private-later"
    r["content"] = r["content"].replace('"tool_call_id": "0"', '"tool_call_id": "' + cid + '"')
    c["tool_call_id"] = r["tool_call_id"] = q["tool_calls"][0]["id"] = cid
    raw["messages"][-1:-1] = [q, r]
    raw["tool_calls"].append(c)
    raw = _measured(raw)
    view = service_followup.audit(raw, with_logs=True)
    assert "logs" not in service_followup.audit(raw)
    [row] = view["logs"]
    assert row["call"] == 4 and row["turn"] == view["first"]["aligned"]["visible_from"] == 3
    assert row["cart"][0]["rpc"] == "shippingservice.GetQuote"
    assert row["tokens_once"] == row["exposure"] == 9
    assert logs.summary([row])["cart_pages"] == {"caller": 1}


def test_incomplete_terminal_report_does_not_hide_linked_tool_evidence():
    raw = _linked(example())
    raw["result"] = raw["messages"][-1]["content"] = "broken"
    assert _read(raw)["cart"][0]["state"] == "caller"


def test_single_newline_difference_does_not_supply_a_bound_page():
    assert _read(example()) == {"state": "unverified", "turn": 1, "call": 1, "visible_from": 2}
