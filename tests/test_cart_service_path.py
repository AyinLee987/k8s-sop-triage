"""Local-only service evidence path. All messages and tool receipts are synthetic."""

import json
from copy import deepcopy

import pytest
from test_cart_decision_review import _append
from test_cart_reply_guards import _page, _raw
from test_cart_rpc_rejection import CART, CONVERT, QUOTE
from test_cart_rpc_review import example
from test_cart_service_check import _query
from test_endpoint_overlap_review import _exchange
from test_service_decision import _batch, _pair
from test_service_decision import _page as page

from scripts import cart_slice_dispatch as study
from scripts import trajectory_review
from triage import cart_service_path as path
from triage import trajectory

_CASES = [(QUOTE, "shippingservice"), (CONVERT, "currencyservice"), (CART, "cartservice")]


def _slice(name, wrapped, full):
    if full:
        return _pair("slice", service=name)
    _, data = page("slice", service=name)
    params = study._broad(wrapped, False)
    data["scope"]["label_selector"] = None
    (row,) = data["results"]
    del row["ports"]
    row["sliceName"] = "example-one"
    if wrapped:
        row["members"][0]["ports"] = None
        data["results"] = [data["results"]]
    return _exchange(params, data, "slice")[:2]


def _case(reason=QUOTE, name="shippingservice", *, wrapped=False, full=False, parallel=False):
    raw = _raw(_page("context", *example(reason, "private-id")))
    service = _pair("service", service=name)
    query = _slice(name, wrapped, full)
    _append(raw, *service)
    _append(raw, *query)
    if parallel:
        raw["messages"][2:-1] = _batch(service, query)
    return raw


def _review(raw):
    old = deepcopy(raw)
    note = path.inspect(raw, trajectory.review(raw))
    assert raw == old
    if note:
        visible = path.markdown(note) + json.dumps(note)
        for word in (
            "private",
            "filter",
            "192.0.2.",
            "example-one",
            "http.req",
            "tool_call_id",
            "jq_expr",
            "Unavailable",
            "rpc error",
        ):
            assert word not in visible
    return note


@pytest.mark.parametrize("reason,name", _CASES)
@pytest.mark.parametrize("reverse", (False, True))
@pytest.mark.parametrize("parallel", (False, True))
@pytest.mark.parametrize("wrapped", (False, True))
@pytest.mark.parametrize("full", (False, True))
def test_first_caller_actual_pages_and_pending_edit_are_separate(
    reason, name, reverse, parallel, wrapped, full
):
    raw = _case(reason, name, parallel=parallel, wrapped=wrapped, full=full)
    if reverse:
        raw["tool_calls"].reverse()
    note = _review(raw)
    assert note["rpc"] == path._RPC[name] and note["decision"] == 2
    assert note["sources"] == [{"call": 3 if reverse else 1, "error_line": 2, "completion_line": 3}]
    assert [s["need"] for s in note["steps"]] == ["both"] + ([] if parallel else ["slice"]) + [
        "matched" if full else "slice"
    ]
    assert "stop" not in note
    first, last = note["steps"][0], note["steps"][-1]
    assert first["slice"] == first["service"] == []
    assert last["turn"] == (3 if parallel else 4)
    assert last["slice"] == [1 if reverse else 3] and last["service"] == [2]
    assert last["target_ready"] == int(full)
    if full:
        assert "draft" not in note and not last["missing"]
    else:
        assert sorted(last["missing"]) == ["name", "port", "protocol"]
        assert note["draft"] == {
            "turn": 2 if parallel else 3,
            "call": 1 if reverse else 3,
            "position": 2 if parallel else 1,
        }
        assert "未执行改稿" in path.markdown(note)


@pytest.mark.parametrize("receipt", (0, 1, 2))
@pytest.mark.parametrize("field", ("data", "params", "status"))
def test_broken_archive_never_certifies_a_future_result(receipt, field):
    raw = _case()
    previous = _review(raw)
    raw["tool_calls"][receipt]["result"][field] = {"status": "error", "params": {}, "data": "other"}[field]
    result = _review(raw)
    if receipt == 0:
        assert result is None
    else:
        assert result["steps"] == previous["steps"][:receipt]
        assert result["stop"] == {"turn": 2 + receipt, "reason": "unverified"}
        if receipt == 2:
            assert result["draft"] == previous["draft"]


def test_late_contradiction_retracts_target_without_rewriting_earlier_decision():
    raw = _raw(_page(*example(QUOTE, "same")), _page(*example(CONVERT, "same")))
    note = _review(raw)
    assert note["decision"] == 2 and note["stop"] == {"turn": 3, "reason": "changed"}
    assert len(note["steps"]) == 1 and "draft" not in note


def test_mixed_callers_are_not_silently_ranked():
    raw = _raw(_page(*example(QUOTE, "one"), *example(CONVERT, "two")))
    assert _review(raw) is None


def test_local_switch_only_and_packet_integrity(tmp_path):
    raw = _case(parallel=True)
    src = tmp_path / "FL01-r1.json"
    src.write_text(json.dumps(raw), encoding="utf8")
    for enabled in (True, False):
        out = tmp_path / str(enabled)
        summary = trajectory_review.prepare(src, out, cart_followup=enabled)
        (packet,) = (out / "packets").iterdir()
        file = out / "local" / packet.stem / "cart_service_path.json"
        index = out / "local" / "cart_service_path.md"
        assert file.exists() == index.exists() == enabled
        assert ("cart_service_path_notes" in summary) == enabled
        assert json.loads(packet.read_bytes()) == trajectory_review.packet(trajectory.review(raw), packet.stem)
        if enabled:
            assert json.loads(file.read_bytes()) == _review(raw)
            assert "第 2 轮前" in index.read_text(encoding="utf8")
            assert "切片自身" in (file.parent / "review.md").read_text(encoding="utf8")


@pytest.mark.parametrize("later", (False, True))
def test_equal_slice_ports_cannot_hide_a_different_selector(later):
    raw = _raw(_page(*example(QUOTE, "private-id")))
    _append(raw, *_query("shippingservice", "selector"))
    _append(raw, *_pair("slice", service="shippingservice"))
    if later:
        _append(raw, *_query("shippingservice", "aligned", cid="new"))
    note = _review(raw)
    first = note["steps"][2]
    assert first["selected"] == ["paymentservice"] and first["expected"] == "shippingservice"
    assert first["need"] == "matched" and first["target_ready"] == 1
    text = path.markdown(note)
    assert "选中 paymentservice，清单期望 shippingservice" in text
    assert ("优先复核选择器" in text) != later
    if later:
        assert note["steps"][-1]["selector"] == "conflict" and "多个取值" in text
