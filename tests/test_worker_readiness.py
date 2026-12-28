"""Control windows count actual probes, not readiness state or all startup failures."""

from __future__ import annotations

import pytest

from experiments.business import worker_readiness_pod as fixture
from scripts import worker_readiness as r


@pytest.mark.parametrize("order", ["10,9", "9,10"])
def test_manifest(order):
    ns = "sop-trace-000011112222"
    owner, pod = fixture.render(ns, order)
    assert owner["metadata"]["name"] == ns
    s = pod["spec"]
    assert s["automountServiceAccountToken"] is False
    assert s["restartPolicy"] == "Never"
    assert not set(s) & {"serviceAccountName", "volumes", "hostNetwork"}
    assert s["activeDeadlineSeconds"] == 200
    server, reader = s["containers"]
    assert server["imagePullPolicy"] == reader["imagePullPolicy"] == "Never"
    assert server["image"] == reader["image"]
    assert server["readinessProbe"] == {"periodSeconds": 5, "grpc": {"port": 8080}}
    assert not {"command", "livenessProbe", "args"} & server.keys()
    assert {e["name"]: e["value"] for e in server["env"]} == {
        "PORT": "8080",
        "DISABLE_PROFILER": "1",
        "PRODUCT_CATALOG_SERVICE_ADDR": "127.0.0.1:13550",
    }
    assert reader["command"][-1] == order
    compile(reader["command"][-2], "test", "exec")


@pytest.mark.parametrize("problem", ["other", "9", "9,9", "", None])
def test_fixed_pairs(problem):
    with pytest.raises(ValueError):
        fixture.render("sop-trace-123456789abc", problem)


@pytest.mark.parametrize(
    "problem",
    [
        "pod",
        "worker",
        "cancel",
        "window",
        "marker",
        "narrow",
        "reset",
        "wrong_time",
        "absent",
        "success",
        "version",
        "event",
        "stage",
        "order",
    ],
)
def test_no_guess(problem):
    b = r.read()[0]
    x = b["samples"]
    if problem == "pod":
        b["pod"] = ""
    if problem == "worker":
        b["releases"][0]["active"] = 8
    if problem == "cancel":
        b["releases"][1]["earliest_release_ns"] = 50
    if problem == "window":
        x[1]["lo"] = 100
        x[1]["start"] = x[1]["end"] - x[1]["hi"] + 100
    if problem == "marker":
        x[-1]["probe"] = "f" * 24
    if problem == "narrow":
        x[2]["lo"] = x[1]["hi"] + 1000
        x[2]["start"] = x[2]["end"] - x[2]["hi"] + x[2]["lo"]
    if problem == "reset":
        x[4]["counts"]["failed"] = 0
    if problem == "wrong_time":
        x[2]["cost"] = 5000
    if problem == "absent":
        x[4]["counts"]["unknown"] = 1
    if problem == "success":
        x[0]["counts"]["success"] = None
    if problem == "version":
        b["image"] = "replacement"
    if problem == "event":
        x[5]["event"]["health"] = 0
    if problem == "stage":
        x[5]["stage"] = "held1"
    if problem == "order":
        b["order"] = "10,9"
    with pytest.raises(ValueError):
        r.assess(b)


def test_weak_signals():
    b = r.read()[0]
    frames = b["samples"]
    frames[2]["counts"]["success"] = frames[1]["counts"]["success"]
    assert not r.assess(b)[0]["supports"]
    frames[5]["exact"] = 0
    assert not r.assess(b)[1]["supports"]
    b = r.read()[0]
    b["samples"][-1]["counts"]["success"] = b["samples"][-2]["counts"]["success"]
    assert not r.assess(b)[1]["supports"]


def test_cpu_is_auxiliary():
    assert r.cpu_delta({}, None) is None
    one = {"cycles": 20, "limited": 4, "timestamp": 300}
    assert r.cpu_delta(one, one) is None
    assert r.cpu_delta(one, {"cycles": 30, "limited": 4, "timestamp": 1300}) == {
        "cycles": 10,
        "limited": 0,
        "gap_ms": 1000,
    }
    assert r.cpu_delta(one, {"cycles": 30, "limited": 3, "timestamp": 1300}) is None


def test_recorded_pairs():
    records = r.read()
    rows = r.summarize(records)
    assert [s["workers"] for s in rows] == [9, 10, 10, 9]
    assert all(s["supports"] for s in rows)
    assert [s["success"] for s in rows] == [1, 0, 0, 1]
    assert [s["failed"] for s in rows] == [0, 1, 1, 0]
    assert [s["events"]["health"] for s in rows] == [0, 1, 1, 0]
    assert not any(s["events"]["connect"] for s in rows)
    assert [s["cpu"]["limited"] for s in rows] == [0, 0, 22, 0]
    with pytest.raises(ValueError):
        r.summarize([records[0], records[0]])
