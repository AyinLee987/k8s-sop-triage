"""Empty member fields, slice evidence and a separate Service may coexist."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_endpoint_query import ARRAY, RAW, query
from test_endpoint_repair import PARENT
from test_service_projection import PORT, with_ports
from test_tool_localization_query import _raw

from scripts import drift_port_usage as usage


def _one(expr=ARRAY, p=None, **kw):
    item = query(expr, [p or {"e": [{"p": []}]}], **kw)
    res = item["result"]
    data = json.loads(res["data"])
    res["data"] = json.dumps({**data, "total_items_processed": 1})
    return item


def _audit(*turns, answer=""):
    raw = _raw(*turns)
    raw["tool_calls"].reverse()
    raw["messages"][-1]["content"] = answer
    before = deepcopy(raw)
    result = usage.audit(raw["messages"], raw["tool_calls"])
    assert raw == before
    assert not any(
        term in json.dumps(result)
        for term in ("shippingservice", "private-", ".items", "50051", "paymentservice", "boutique")
    )
    return result


def test_same_batch_service_cannot_fill_in_an_absent_member_field():
    params, data = with_ports([PORT])
    svc = _one(params["jq_expr"], data["results"][0], kind="services", version="v1")
    report = _audit([_one(), svc], answer="Check Service ports. No endpoint data.")
    (row,) = report["rows"]
    assert (row["issued"], row["archive"], row["visible_from"]) == (1, 2, 2)
    assert not row["reusable"] and not row["slices_showing_ports"]
    assert report["service_pages"] == [{"issued": 2, "turn": 1, "visible_from": 2, "mapping": {"matches": 1}}]
    assert row["mentions"] == [2]


def test_same_slice_numbers_authorize_reuse_not_service_health():
    port = {"ports": [{"n": 9100}], "e": [{"p": []}, {"p": []}]}
    report = _audit([_one(PARENT, port)])
    (row,) = report["rows"]
    assert row["slices_showing_ports"] == 1 and row["reusable"] and row["empty_members"] == 2
    assert not row["mentions"] and not report["service_pages"]


def test_later_draft_and_parallel_read_are_distinct():
    rows = _audit([_one(RAW, {"e": [{"p": None}]}), _one()], [_one()])["rows"]
    assert rows[0]["nested"] == "plain"
    assert {(p["phase"], p["issued"]) for p in rows[0]["peers"]} == {("parallel", 2), ("later", 3)}
    assert all(p["phase"] == "earlier" for p in rows[-1]["peers"])


@pytest.mark.parametrize(
    "item", [_one(version="v1"), _one(notes=["warning"]), _one(p={"e": []}), _one(p={"e": [{"p": [80]}]})]
)
def test_do_not_count_unverified_unrelated_or_nonempty_values(item):
    assert not _audit([item])["rows"]


@pytest.mark.parametrize(
    ("text", "cues"),
    [
        ("A report can support transport.", set()),
        ("Verify EndpointSlice ports", {"slice", "check", "slice_check"}),
        ("Service 端口缺失。切片正常", {"absence", "service"}),
        ("EndpointSlice ready，端口正常", {"match"}),
        ("切片端口为空", {"slice", "absence", "slice_absence"}),
        (r"\u7aef\u53e3正确", {"match"}),
        ("EndpointSlice ports do not match", {"slice", "match", "slice_match"}),
    ],
)
def test_cues_are_not_verdicts_or_combined_across_fragments(text, cues):
    assert set(usage._cues(usage._fragments({"content": text}))) == cues


def test_bad_count_or_stored_result_invalidates_the_run():
    raw = _raw([_one()])
    raw["tool_calls"][0]["result"]["data"] = "{}"
    with pytest.raises(ValueError):
        usage.audit(raw["messages"], raw["tool_calls"])
    with pytest.raises(ValueError):
        _audit([query(ARRAY, [{"e": [{"p": []}]}])])
