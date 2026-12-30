"""Synthetic one-node pages for the R287 handoff. No cluster or model access."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from scripts import ticket_probe_window as window

NODE = "test-node"
POD = "redis-cart-abcdefghij-12345"
UID = "private-uid"
CID = "containerd://private-cid"


def status(name):
    return {"name": name, "containerID": CID + "-" + name, "restartCount": 0}


def pod():
    return {
        "metadata": {
            "name": POD,
            "labels": {"app": "redis-cart"},
            "namespace": "boutique",
            "uid": UID,
        },
        "spec": {
            "nodeName": NODE,
            "containers": [
                {
                    "name": "redis",
                    "livenessProbe": {"tcpSocket": {"port": 6379}},
                    "env": [{"name": "test", "value": "do-not-export"}],
                },
                {"name": "log-shipper"},
            ],
            "initContainers": [
                {"name": "once"},
                {"name": "monitor", "restartPolicy": "Always"},
            ],
        },
        "status": {
            "podIP": "192.0.2.1",
            "containerStatuses": [status("log-shipper"), status("redis")],
            "initContainerStatuses": [status("once"), status("monitor")],
        },
    }


def page(n=10, slow=1, *, failed=None, unknown=None):
    label = f'namespace="boutique",pod="{POD}",container="redis",probe_type="Liveness"'
    hist = "prober_probe_duration_seconds"
    lines = ["process_start_time_seconds 1.7e+09", "# operator private data"]
    for name, count in [
        ("successful", n - (unknown or 0)),
        ("failed", failed),
        ("unknown", unknown),
    ]:
        if count is not None:
            lines.append(
                f'prober_probe_total{{{label},pod_uid="{UID}",result="{name}"}} {count}'
            )
    lines.extend(
        [
            f'{hist}_bucket{{le="0.1",{label}}} {n - slow}',
            f'{hist}_bucket{{le="+Inf",{label}}} {n}',
            f"{hist}_count{{{label}}} {n}",
            f"{hist}_sum{{{label}}} {(n + slow) / 10}",
        ]
    )
    return "\n".join(lines)


def before():
    return window.snapshot([pod()], page(), NODE)


def interval(end, start=None):
    return next(
        row
        for row in window.compare(start or before(), end)
        if row["container"] == "redis"
    )


def test_serializable_private_projection_and_identical_control():
    src = pod()
    a = before()
    b = window.snapshot([src], page(16, 6), NODE)
    c = window.snapshot([src], page(16, 1), NODE)
    assert src == pod()
    for state in (a, b, c):
        s = json.dumps(state, allow_nan=False)
        assert all(
            k not in s
            for k in (
                POD,
                UID,
                CID,
                NODE,
                "do-not-export",
                "192.0.2.1",
                "operator private",
                "port",
            )
        )
        assert json.loads(s) == state
    slow = window.compare(a, b)
    fast = window.compare(a, c)
    assert [r["container"] for r in slow] == ["log-shipper", "monitor", "redis"]
    assert all(r["status"] == "no_probe" and r["slow"] is None for r in slow[:2])
    assert slow[-1] == {
        "service": "redis-cart",
        "container": "redis",
        "mode": "tcpSocket",
        "status": "ok",
        "success": 6,
        "failed": 0,
        "unknown": 0,
        "slow": 5,
    }
    assert fast[-1]["slow"] == 0
    assert slow[:-1] == fast[:-1] and {**slow[-1], "slow": 0} == fast[-1]


@pytest.mark.parametrize(
    ("args", "expected", "success", "failed", "unknown"),
    [
        ((13, 1, None, None), "short", 3, 0, 0),
        ((14, 5, None, None), "ok", 4, 0, 0),
        ((14, 1, 1, None), "failed", 4, 1, 0),
        ((15, 2, None, 1), "unknown", 4, 0, 1),
        ((9, 1, None, None), "counter_reset", None, None, None),
        ((14, 0, None, None), "inconsistent_metrics", None, None, None),
    ],
)
def test_counts_and_unknowns(args, expected, success, failed, unknown):
    n, slow, f, u = args
    row = interval(window.snapshot([pod()], page(n, slow, failed=f, unknown=u), NODE))
    assert row["status"] == expected
    assert (row["success"], row["failed"], row["unknown"]) == (success, failed, unknown)
    assert row["slow"] == (4 if expected == "ok" else None)


@pytest.mark.parametrize(
    ("key", "reason"),
    [
        ("node", "node_changed"),
        ("wrong_node", "wrong_node"),
        ("epoch", "epoch_changed"),
        ("pod", "pod_changed"),
        ("uid", "pod_changed"),
        ("containerID", "container_changed"),
        ("restartCount", "restart_changed"),
        ("container_missing", "unbound_container"),
        ("restart_bool", "unbound_container"),
        ("missing_id", "unbound_identity"),
        ("probe", "probe_changed"),
        ("foreign_uid", "unbound_uid"),
        ("duplicate", "ambiguous_series"),
        ("missing_series", "missing_metrics"),
        ("marker", "invalid_epoch"),
        ("terminating", "terminating"),
    ],
)
def test_identity_and_measurement_mismatch(key, reason):
    item = pod()
    text = page(15, 2)
    node = NODE
    target = item["status"]["containerStatuses"][1]
    if key == "node":
        node = item["spec"]["nodeName"] = "next"
    elif key == "wrong_node":
        item["spec"]["nodeName"] = "elsewhere"
    elif key == "epoch":
        text = text.replace("1.7e+09", "1700000000.0001")
    elif key == "pod":
        name = item["metadata"]["name"] = POD + "x"
        text = text.replace(POD, name)
    elif key == "uid":
        item["metadata"]["uid"] = "next"
        text = text.replace(UID, "next")
    elif key == "containerID":
        target[key] = "other"
    elif key == "restartCount":
        target[key] = 1
    elif key == "container_missing":
        item["status"]["containerStatuses"].pop()
    elif key == "restart_bool":
        target["restartCount"] = False
    elif key == "missing_id":
        target.pop("containerID")
    elif key == "probe":
        item["spec"]["containers"][0]["livenessProbe"] = {"grpc": {"port": 6379}}
    elif key == "foreign_uid":
        text = text.replace(UID, "foreign")
    elif key == "duplicate":
        text += "\n" + text.splitlines()[-1]
    elif key == "missing_series":
        text = text.replace('le="0.1"', 'le="0.5"')
    elif key == "marker":
        text += "\nprocess_start_time_seconds 12345"
    elif key == "terminating":
        item["metadata"]["deletionTimestamp"] = "scheduled"
    else:
        pytest.fail("unknown mutation")
    row = interval(window.snapshot([item], text, node))
    assert row["status"] == reason
    assert all(row[k] is None for k in ("success", "failed", "unknown", "slow"))


def test_multiple_pods_and_missing_rows_do_not_cross_fill():
    a, b = before(), window.snapshot([pod()], page(14), NODE)
    duplicated = deepcopy(b)
    duplicated["rows"].append(duplicated["rows"][-1])
    assert interval(duplicated)["status"] == "multiple_containers"
    b["rows"].pop()
    assert interval(b)["status"] == "missing_end"
    assert interval(a, b)["status"] == "missing_start"
    item = pod()
    item["metadata"]["labels"]["app"] = "cartservice"
    with pytest.raises(ValueError, match="deployment"):
        window.snapshot([item], page(), NODE)
    item["metadata"]["namespace"] = "elsewhere"
    with pytest.raises(ValueError):
        window.snapshot([item], page(), NODE)


def test_independent_services_and_true_liveness_only():
    a, b = pod(), pod()
    renamed = "cartservice-other-98765"
    b["metadata"].update(name=renamed, uid="unique", labels={"app": "cartservice"})
    b["spec"]["containers"] = [
        {"name": "server", "livenessProbe": {"grpc": {"port": 7070}}}
    ]
    b["spec"].pop("initContainers")
    b["status"]["containerStatuses"] = [status("server")]

    def capture(n):
        pattern = (
            page(n, 1)
            .split("\n", 1)[1]
            .replace(UID, "unique")
            .replace(POD, renamed)
            .replace('"redis"', '"server"')
        )
        text = "\n".join(
            [page(n, n - 9), pattern, pattern.replace("Liveness", "Readiness")]
        )
        return window.snapshot([b, a], text, NODE)

    rows = window.compare(capture(10), capture(14))
    assert [
        (r["service"], r["mode"], r["slow"]) for r in rows if r["status"] == "ok"
    ] == [("cartservice", "grpc", 0), ("redis-cart", "tcpSocket", 4)]
