"""R316. Instrument a disposable copy, keeping both observations and fault states private."""

from __future__ import annotations

from pathlib import Path

from triage.redecision import require

ENTRY = Path(__file__).with_name("probe_timing_entry.py")
RUNTIME = "/var/run/timing"
NAME = "recommendationservice"
CASES = {"H01": "network", "H02": "app", "H03": "app", "H04": "network"}
PORTS = {
    "emailservice": 8080,
    "checkoutservice": 5050,
    NAME: 8080,
    "paymentservice": 50051,
    "productcatalogservice": 3550,
    "cartservice": 7070,
    "currencyservice": 7000,
    "shippingservice": 50051,
    "adservice": 9555,
}


def install(objects):
    """Return a single static entry ConfigMap. No condition is stored in a manifest."""
    (dep,) = [
        v
        for v in objects
        if v["kind"] == "Deployment" and v["metadata"]["name"] == NAME
    ]
    require(dep["metadata"]["namespace"] == "boutique")
    pod = dep["spec"]["template"]["spec"]
    (server,) = pod["containers"]
    require(
        "command" not in server
        and "volumeMounts" not in server
        and "volumes" not in pod
    )
    require(
        server["readinessProbe"]
        == server["livenessProbe"]
        == {"grpc": {"port": 8080}, "periodSeconds": 5}
    )
    require(
        server["securityContext"]["readOnlyRootFilesystem"]
        and pod["securityContext"]["fsGroup"] == 1000
    )
    pod["volumes"] = [
        {"name": "measurement", "configMap": {"name": "measurement-entry"}},
        {"name": "local-timing", "emptyDir": {"sizeLimit": "4Mi"}},
    ]
    server["volumeMounts"] = [
        {"name": "measurement", "mountPath": "/opt/measurement", "readOnly": True},
        {"name": "local-timing", "mountPath": RUNTIME},
    ]
    server["command"] = ["python", "-B", "-u", "/opt/measurement/entry.py"]
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "immutable": True,
        "metadata": {"namespace": "boutique", "name": "measurement-entry"},
        "data": {"entry.py": ENTRY.read_text(encoding="utf8")},
    }


def shape(scenario, name):
    """Drop only the network operation and corresponding check on the application arm."""
    from copy import deepcopy

    require(name in CASES and scenario["id"] == "FL08" and scenario["bank"] == 4)
    result = deepcopy(scenario)
    if CASES[name] == "app":
        steps = result["inject"]
        checks = result["confirm"]["checks"]
        require(len(steps) == 10 and steps[6] == {"sleep": 25})
        require(
            steps[8]["kubectl"]
            == ["apply", "-f", "{repo}/scenarios/netem/injector-boutique-v4-FL08.yaml"]
        )
        require(
            "net-injector" in steps[7]["kubectl"]
            and "pod/net-injector" in steps[9]["kubectl"]
        )
        require(
            len(checks) == 2
            and checks[0]["type"] == "slow_requests"
            and checks[1]["text"] == "netem applied: 1"
        )
        del steps[7:]
        del checks[1:]
    return result
