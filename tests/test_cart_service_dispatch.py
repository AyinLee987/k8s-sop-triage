"""Synthetic Service replies and synthetic cart logs. No Holmes checkout or external tools."""

import json
from copy import deepcopy

import pytest
import test_cart_decision_dispatch as harness
from test_endpoint_overlap_review import _exchange
from test_service_targets_controls import _synthetic

from scripts import cart_service_dispatch as task

logs = harness.logs


@pytest.fixture
def services(monkeypatch):
    calls = []

    def reply(folder, template, name, kind, objects, params):
        assert kind == "services" and params == task.controls._fixed(name, kind)
        return _synthetic(name, kind, objects)[2]["result"]["data"]

    def dispatch(api, fixed, reply_for, *, history, call_id):
        assert [c["tool_call_id"] for c in history] == ["entry", "followup"]
        assert fixed == task.controls._fixed(call_id, "services")
        data = json.loads(reply_for(fixed))
        calls.append((call_id, deepcopy(history), data["results"][0]))
        request, message, receipt = _exchange(fixed, data, call_id)
        return request["tool_calls"][0], message, receipt

    monkeypatch.setattr(task.controls, "_reply", reply)
    monkeypatch.setattr(task.capture.paged_query_controls, "dispatch", dispatch)
    return calls


def test_eight_identical_entries_and_two_service_budgets(services, logs):
    api, runner = harness._boundary()
    report = task.experiment(api, logs, None, None)
    assert runner.ids == ["entry", "followup"] * 8
    assert runner.backend.fetch_pod_logs is None
    summary = report["summary"]
    assert summary["log_reads"] == 16 and summary["same_initial_response"] == 8
    assert summary["worlds"] == 24 and summary["model_calls"] == 0
    assert summary["service_reads"] == len(services) == 42
    for budget, calls, pairs in [("1", 18, 144), ("3", 24, 162)]:
        assert summary["by_service_budget"][budget] == {
            "recovered": 162,
            "unresolved": 27,
            "conflict": 27,
            "pending": 0,
            "service_reads": calls,
            "pending_services": 24 - calls,
            "checked_pairs": pairs,
            "pending_pairs": 162 - pairs,
            "selector_differences": calls // 3,
            "port_differences": calls // 3,
        }
    cases = report["cases"]
    assert cases["read"]["services"] == ["cartservice"]
    assert cases["probes"]["services"] == cases["conflict"]["services"] == []
    mixed = cases["mixed"]
    assert mixed["services"] == ["currencyservice", "cartservice", "shippingservice"]
    for mode, stats in mixed["runs"].items():
        assert stats["1"]["pending_pairs"] == 6 and stats["3"]["pending_pairs"] == 0
        assert stats["3"]["selector_differences"] == 3 * (mode == "selector")
        assert stats["3"]["port_differences"] == 3 * (mode == "port")
    for service, port in (("cartservice", 7070), ("currencyservice", 7000), ("shippingservice", 50051)):
        outcomes = {
            (r["selector"]["app"], r["ports"][0]["targetPort"]) for name, _, r in services if name == service
        }
        assert outcomes == {(service, port), ("paymentservice", port), (service, port + 1)}
    text = json.dumps(report)
    for key in ("synthetic-", "example-", "tool_call", "http.req", "rpc error", "jq_expr", "ping failed"):
        assert key not in text


@pytest.mark.parametrize("case", ["read", "mixed"])
def test_hidden_read_and_interleaved_errors_are_all_present_before_filtering(case, logs):
    rows = task._wire(case).splitlines()[-18::2]
    kinds = ["read"] * 9 if case == "read" else ["convert", "read", "quote"] * 3
    for index, (row, kind) in enumerate(zip(rows, kinds, strict=True)):
        event = json.loads(row[row.index("{") :])
        assert event["http.req.id"] == f"synthetic-{index}"
        assert event["error"].startswith(task.pages._ERRORS[kind] + "rpc error: code = Unavailable desc = ")
        if kind == "read":
            assert event["error"].endswith("ping failed")


@pytest.mark.parametrize("damage", ["selector", "port", "issued", "method", "witness", "prior"])
def test_wrong_fields_or_witnesses_cannot_pass_independent_checks(services, logs, monkeypatch, damage):
    link = task.cart_service_check.link

    def wrong(*args, **kwargs):
        result = link(*args, **kwargs)
        item = result["groups"][0]
        if damage == "selector":
            item["selected_app"] = "paymentservice"
        elif damage == "port":
            item["ports"] = "different"
        elif damage == "issued":
            item["observation"]["issued"] = 1
        elif damage == "method":
            result["method_entry"] = "confirmed"
        elif damage == "witness":
            item["witnesses"][0]["later"]["error_line"] += 2
        else:
            item["prior"] = [1]
        return result

    monkeypatch.setattr(task.cart_service_check, "link", wrong)
    with pytest.raises(ValueError):
        task.experiment(harness._boundary()[0], logs, None, None)


def test_wrong_service_query_cannot_reach_the_dispatcher(services, logs, monkeypatch):
    preview = task.cart_service_check.preview

    def wrong(*args, **kwargs):
        draft = preview(*args, **kwargs)
        draft.queries[0]["arguments"]["field_selector"] = "metadata.name=cartservice"
        return draft

    monkeypatch.setattr(task.cart_service_check, "preview", wrong)
    with pytest.raises(ValueError):
        task.experiment(harness._boundary()[0], logs, None, None)
    assert not services


@pytest.mark.parametrize("damage", ["no_op", "wrong_row", "receipt", "history"])
def test_whole_projected_tuple_and_receipt_must_agree(services, monkeypatch, damage):
    dispatch = task.capture.paged_query_controls.dispatch

    def changed(api, fixed, reply_for, *, history, call_id):
        request, reply, receipt = dispatch(api, fixed, reply_for, history=history, call_id=call_id)
        if damage == "history":
            history.clear()
        elif damage == "receipt":
            receipt["result"]["data"] += " "
        else:
            data = json.loads(receipt["result"]["data"])
            port = data["results"][0]["ports"][0]
            if damage == "no_op":
                port["targetPort"] = port["port"]
            else:
                port["port"] += 1
            sent, reply, receipt = _exchange(fixed, data, call_id)
            request = sent["tool_calls"][0]
        return request, reply, receipt

    monkeypatch.setattr(task.capture.paged_query_controls, "dispatch", changed)
    history = [{"tool_call_id": cid} for cid in ("entry", "followup")]
    with pytest.raises(ValueError):
        task._dispatch(None, None, None, "cartservice", "port", history)


def test_cli_refuses_overwrite_and_redacts_failures(tmp_path, monkeypatch, capsys):
    out = tmp_path / "summary.json"
    args = ["--source", "unused", "--jq", "unused", "--out", str(out)]
    out.write_bytes(b"keep")
    monkeypatch.setattr(task, "reproduce", lambda *args: pytest.fail("unexpected dispatch"))
    with pytest.raises(SystemExit):
        task.main(args)
    assert out.read_bytes() == b"keep"

    def fail(*args):
        raise ValueError("private failure")

    monkeypatch.setattr(task, "reproduce", fail)
    fresh = tmp_path / "fresh.json"
    with pytest.raises(SystemExit):
        task.main([*args[:-1], str(fresh)])
    assert "private" not in capsys.readouterr().err and not fresh.exists()
