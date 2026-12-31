"""The trace collector and the two method-specific headers stay in the lab copy."""

import json

import pytest

from experiments.business import cart_switch as sw

NS = "sop-copy-123456123456"


def test_ledger_rejects_repeat_and_wrong_shape():
    ledger = sw.generate()
    ledger[2][0][1] = ledger[44][1][1]
    with pytest.raises(ValueError):
        sw.verify(ledger)
    with pytest.raises(ValueError):
        sw.verify(ledger[:-1])


def test_isolated_collector_receives_only_registered_trace_keys():
    ledger = sw.generate()
    _, items, changes, _ = sw.render(NS, ledger)
    for obj in items:
        if obj["kind"] != "Deployment":
            continue
        pod = obj["spec"]["template"]["spec"]
        if obj["metadata"]["name"] != "frontend":
            assert all(c["name"] != sw.SINK for c in pod["containers"])
            continue
        server, sink = pod["containers"]
        assert sink["imagePullPolicy"] == "Never"
        env = {e["name"]: e["value"] for e in server["env"] if "value" in e}
        assert env["ENABLE_TRACING"] == "1"
        assert env["COLLECTOR_SERVICE_ADDR"] == "127.0.0.1:14317"
        assert not pod["automountServiceAccountToken"] and not sink.get("ports")
        assert all(
            t in sink["command"][-1] and p not in sink["command"][-1]
            for row in ledger
            for t, p in row
        )
        assert "if tid not in allowed:" in sink["command"][-1]
    assert list(changes) == list(sw.copy.ORDER)


def test_only_assigned_visits_are_in_the_client():
    ledger = sw.generate()
    for stage in range(9):
        spec = sw.pod(NS, stage, sw.slow_probe.IMAGE, ledger)
        assert spec["metadata"]["name"] == f"slow-probe-{stage}"
        code = spec["spec"]["containers"][0]["command"][-1]
        assert sum(x in code for row in ledger for x, _ in row) == (48 if stage else 2)
        assert sum(p in code for row in ledger for _, p in row) == (48 if stage else 2)
        assert 'headers["traceparent"]' in code and 'cookie["traceparent"]' in code
        assert "1_837_000_000".replace("_", "") in code
    with pytest.raises(ValueError):
        sw.pod(NS, 9, sw.slow_probe.IMAGE, ledger)
    assert "traceparent" not in json.dumps(sw.client.pod(NS, 1, sw.slow_probe.IMAGE))
