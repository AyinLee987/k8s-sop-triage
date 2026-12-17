"""An original synthetic checkout answer and its caller-supplied receipt never cross investigations."""

import json
from copy import deepcopy
from unittest.mock import patch

import pytest
from test_log_delivery import Record
from test_series_followup import _answer, _history

from scripts import series_receipt_repro as study
from triage import log_delivery, series_followup, series_receipt


def _note(visible=0, hidden=6, omitted=9):
    def group(n, total):
        return {"inside": n, "endpoint": 0, "clock_conflict": 0, "other": total - n}

    return {
        "check": "payment_entries",
        "multiple_containers": False,
        "current": "read",
        "previous": "read",
        "previous_rows": 0,
        "total": 80 + omitted,
        "current_rows": 80 + omitted,
        "shown": 80,
        "omitted": omitted,
        "visible": group(visible, 80),
        "hidden": group(hidden, omitted),
    }


def _objects():
    history = _history()
    pending = _answer()
    args = series_followup.preview(history, pending).params
    req = Record(id="fresh-private", function=Record(name="fetch_pod_logs", arguments=json.dumps(args)))
    return history, pending, req


def _pair(note):
    history, pending, req = _objects()
    ready = series_receipt.prepare(history, pending, req)
    assert ready and "private" not in repr(ready)
    result = Record(
        data="private-body",
        params=json.loads(req.function.arguments),
        status="success",
        return_code=0,
        error=None,
    )
    call = Record(tool_name=req.function.name, tool_call_id=req.id, result=result)
    meta = {"tool_name": req.function.name, "tool_call_id": req.id}
    text = f"Params used for the tool call: {req.function.arguments}. The tool call output follows on the next line.\ntool_call_metadata={json.dumps(meta)}{result.data}"
    msg = {"role": "tool", "name": req.function.name, "tool_call_id": req.id, "content": text}
    with patch.object(log_delivery.log_observer, "profile", return_value=(result, note)):

        def invoke(request):
            assert request is req and observed(None, request) is result
            return call

        observed = log_delivery.observe(lambda *_: result, payment_entries=True)
        got, receipt = log_delivery.dispatch(invoke, req)
    assert got is call and receipt
    return ready, [history, pending, req, call, msg, receipt]


@pytest.mark.parametrize(
    ("visible", "hidden", "omitted", "page", "after", "missing"),
    [
        (0, 6, 9, "clipped", "too_few", 1),
        (2, 5, 5, "clipped", "check_links", 0),
        (0, 7, 9, "clipped", "check_links", 0),
        (5, 1, 1, "too_few", "too_few", 1),
        (7, 0, 0, "check_links", "check_links", 0),
        (8, 1, 1, "check_links", "check_links", 0),
        (0, 0, 0, "too_few", "too_few", 7),
    ],
)
def test_bounds_include_only_possible_hidden_occurrences(visible, hidden, omitted, page, after, missing):
    ready, inputs = _pair(_note(visible, hidden, omitted))
    data = ready.review(*inputs)
    assert data["page_only"] == page and data["after_capture"] == after
    assert data["shortfall"] == missing and data["samples"] == 7
    description = series_receipt.describe(data)
    assert ("不能据此判断支付未发生" in description) == bool(missing)
    assert ("订单标识" in description) == (missing == 0)
    for token in ("private", "pod_name", "2027-", "user_id", "digest", "request"):
        assert token not in description + repr(data)
    data.clear()
    assert ready.review(*inputs)["samples"] == 7


@pytest.mark.parametrize("bad", ["id", "limit", "time", "pod", "namespace", "filter", "extra", "type"])
def test_only_a_fresh_exact_draft_can_be_bound(bad):
    history, pending, req = _objects()
    if bad == "id":
        req.id = history[1]["tool_calls"][0]["id"]
    else:
        keys = {
            "limit": ("limit", 81),
            "time": ("start_time", "2027-02-03T03:06:01Z"),
            "pod": ("pod_name", "paymentservice-private-other"),
            "namespace": ("namespace", "elsewhere"),
            "filter": ("filter", "Charge"),
            "extra": ("added", True),
            "type": ("limit", 80.0),
        }
        k, v = keys[bad]
        req.function.arguments = json.dumps({**json.loads(req.function.arguments), k: v})
    assert not series_receipt.prepare(history, pending, req)


@pytest.mark.parametrize(
    "part", ["history", "answer", "request", "args", "call", "message", "receipt", "all_new"]
)
def test_reject_changed_context_and_swaps_even_if_the_same_page_is_delivered(part):
    ready, inputs = _pair(_note())
    _, other = _pair(_note(hidden=7))
    if part == "history":
        inputs[0][0]["content"] += "!"
    elif part == "answer":
        inputs[1]["content"] += " "
    elif part == "args":
        inputs[2].function.arguments += " "
    elif part == "message":
        inputs[4]["content"] += " "
    elif part == "all_new":
        inputs = other
    else:
        index = {"request": 2, "call": 3, "receipt": 5}[part]
        inputs[index] = other[index]
    assert not ready.review(*inputs)


@pytest.mark.parametrize(
    "defect", ["kind", "source", "omitted", "unknown", "clock", "negative", "bool", "total", "count", "reader"]
)
def test_inconsistent_or_unsupported_tally_never_reaches_the_report(defect):
    note = _note()
    if defect == "kind":
        note["check"] = "levels"
    if defect == "source":
        note["previous"] = "failed"
    if defect == "omitted":
        note["omitted"] += 1
    if defect == "unknown":
        note["visible"]["unrecognized"] = 0
    if defect == "clock":
        note["hidden"].update(inside=5, clock_conflict=1)
    if defect == "negative":
        note["hidden"].update(inside=-1, other=10)
    if defect == "bool":
        note["visible"]["inside"] = False
    if defect == "total":
        note["total"] -= 1
    if defect == "count":
        del note["visible"]
    if defect == "reader":
        note["multiple_containers"] = True
    ready, inputs = _pair(note)
    assert ready.review(*inputs) is None and series_receipt.describe(None) == ""


def test_grid_is_matched_on_both_page_length_and_every_retained_line():
    counts = []
    for family, n, cap, variants in study._groups():
        if family == "hidden":
            data = [study.windows._payment(k).splitlines() for k in variants]
            assert all(len(rows) == len(data[0]) and rows[-cap:] == data[0][-cap:] for rows in data)
            assert [k.count("C") for k in variants] == [n - 1, n, n + 1]
        counts.extend([family] * len(variants))
    assert counts.count("hidden") == 45 and len(counts) == 60


def test_a_history_copy_does_not_have_to_retain_a_residual_private_draft():
    ready, inputs = _pair(_note())
    inputs[:2] = deepcopy(inputs[:2])
    assert ready.review(*inputs)["shortfall"] == 1
    assert not any(isinstance(value, (dict, list, str)) for value in vars(ready).values())
