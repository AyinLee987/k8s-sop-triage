"""Complete projected columns with missing values are not a missing projection."""

from copy import deepcopy

import pytest
import service_port_values_replay as replay
from test_endpoint_overlap_review import _exchange
from test_service_assist import _send, _stop
from test_service_decision import _NAME, _batch, _page, _pair

from triage import cart_service_path, service_assist, service_decision


def test_same_pages_cannot_supply_values_absent_from_every_tuple():
    assert replay.collect()["counts"] == {
        "gaps": 48,
        "normal_requests": 48,
        "normal_still_unresolved": 48,
        "stable_held": 48,
        "controls": 72,
    }


@pytest.mark.parametrize("mode", replay._GAPS)
@pytest.mark.parametrize("budget", [0, 1, 2])
def test_only_the_caller_can_guarantee_immutable_objects(mode, budget):
    h = replay._history(_NAME, mode, False)
    before = deepcopy(h)
    result = service_assist.run(h, _NAME, budget=budget, dispatch_batch=_stop, stable_snapshot=True)
    assert result.state == "idle" and result.offered == 0 and before == h
    assert "待查 2 条" in cart_service_path._summary(result.summary)
    assert service_decision.link(h, _NAME, [], budget=budget, stable_snapshot=True) == result.summary
    assert (
        service_decision.link(
            h, _NAME, [replay.trial._batch(_NAME, "follow", False)], budget=budget, stable_snapshot=True
        )
        is None
    )
    # With normal reads a later page can contain a new value.
    live = service_assist.run(h, _NAME, budget=1, dispatch_batch=lambda b: _send(h, b))
    assert live.state == "checked" and live.offered == 1 and live.summary["need"] == "matched"
    assert live.summary["slice_basis"] == 4


@pytest.mark.parametrize(
    "mode",
    [
        "name",
        "protocol",
        "port",
        "scope",
        "filter",
        "selector",
        "malformed",
        "false",
        "range",
        "ambiguous",
        "missing",
        "empty",
        "error",
        "count",
        "pending",
    ],
)
def test_do_not_suppress_a_read_that_might_add_or_verify_information(mode):
    params, data = _page("slice")
    expr = params["jq_expr"].replace("members:", "entries:")
    row = data["results"][0]
    row["entries"] = row.pop("members")
    port = row["ports"][0]
    port["name"] = None
    if mode in ("name", "protocol", "port"):
        expr = expr.replace(
            "{name,protocol,port}", "{" + ",".join(k for k in ("name", "protocol", "port") if k != mode) + "}"
        )
        del port[mode]
    elif mode == "scope":
        params["label_selector"] = data["scope"]["label_selector"] = None
    elif mode == "selector":
        params["field_selector"] = data["scope"]["field_selector"] = "metadata.name=only"
        expr = expr.replace("{svc:", "{name:.metadata.name,svc:")
        row["name"] = "only"
    elif mode == "filter":
        expr = expr.replace("|", '| select(.metadata.labels["kubernetes.io/service-name"]=="frontend") |', 1)
    elif mode == "malformed":
        port["protocol"] = "other"
    elif mode == "false":
        port["port"] = True
    elif mode == "range":
        port["port"] = 65536
    elif mode == "ambiguous":
        row["ports"].append({"name": "http", "protocol": "TCP", "port": None})
        port.update(name="http", port="8080")
    elif mode == "missing":
        del port["name"]
    elif mode == "empty":
        data.update(matches_found=0, results=[])
    elif mode == "error":
        data["stderr"] = "synthetic error"
    elif mode == "count":
        data["total_items_processed"] += 1
    params["jq_expr"] = expr
    messages = _batch(_pair("service"), _exchange(params, data, "custom")[:2])
    if mode == "pending":
        messages.append(_pair("service", service="cartservice", cid="pending")[0])
    plan = service_decision.preview(messages, _NAME, budget=1, stable_snapshot=True)
    assert plan.summary["need"] == "slice" and plan.summary["selected"] == ["slice"]


@pytest.mark.parametrize("flag", [None, 1, 0, "true", [], {}])
def test_only_a_boolean_controls_snapshot_reuse(flag):
    h = replay._history(_NAME, "empty", False)
    assert service_decision.preview(h, _NAME, budget=1, stable_snapshot=flag) is None
    assert service_decision.link(h, _NAME, [], budget=1, stable_snapshot=flag) is None
    assert service_assist.run(h, _NAME, budget=1, dispatch_batch=_stop, stable_snapshot=flag).state == "invalid"
