"""Synchronous periodic pairs, start drift, missing polls and ambiguous references."""

import pytest

from scripts import probe_phase as p

W = ((0, 120 * p.NS), (210 * p.NS, 360 * p.NS))


def tracks(step=0):
    # The first sequence moves from 9.8 to 10.4 seconds, crossing a UTC digit.
    return sorted(
        i * p.PERIOD + (x + (step if i >= 16 else 0)) * p.MS
        for i in range(-1, 37)
        for x in (1700, 9800)
    )


def reference(ambient):
    samples = tracks()
    return {
        "all": sorted(samples + ambient),
        "external": ambient,
        "only_time": ambient,
        "unresolved": [],
    }


@pytest.mark.parametrize("jump", [600, -600, 999, 0, 1000])
def test_both_permutations(jump):
    result = p.phase(tracks(jump), tracks(), W)
    assert result["shifts_ms"] == [[jump, jump], [jump, jump]]


@pytest.mark.parametrize(
    "bad", ["missing", "duplicate", "extra", "order", "large jump", "jitter"]
)
def test_no_stitching(bad):
    x = tracks()
    if bad == "missing":
        x.pop(32)
    if bad == "duplicate":
        x.insert(32, x[32])
    if bad == "extra":
        x.insert(32, x[32] - 300 * p.MS)
    if bad == "order":
        x[32], x[33] = x[33], x[32]
    if bad == "large jump":
        x = tracks(1300)
    if bad == "jitter":
        x[10] += 150 * p.MS
    with pytest.raises(ValueError):
        p.phase(x, tracks(), W)


def test_matching_only_supported_polls():
    ambient = [i * p.PERIOD + 3 * p.NS for i in range(36) if i % 6]
    result = p.compare(tracks(), reference(ambient), W)
    # Ticks 21..35 include two homepage polls (24 and 30).
    assert result["removed_per_window"] == [10, 13]
    assert [s["unpaired"] for s in result["all"]["windows"]] == [10, 13]
    assert all(s["unpaired"] == 0 for s in result["ordered_clean"]["windows"])
    assert result["fixed"]["shifts_ms"] == [[0, 0], [0, 0]]
    assert result["mixing_sufficient"] is False


def test_ambiguity():
    item = reference([])
    item["unresolved"] = [20 * p.NS]
    assert p.compare(tracks(), item, W)["fixed"] is None
    item = reference([])
    item["all"].pop(34)
    assert p.compare(tracks(), item, W)["fixed"] is None


def test_directed_signal():
    assert p.similar([500, 700])
    assert not p.similar([-600, -600])
    assert not p.similar([600, 0])
    assert not p.similar([600])


def installation():
    pods = []
    for name in ("cartservice", "frontend", "uptime-checker"):
        probe = {"periodSeconds": 10, "httpGet": {"port": 8080}, "grpc": {"port": 7070}}
        started = "2026-01-01T00:00:00Z"
        pods.append(
            {
                "metadata": {"name": name, "uid": name, "labels": {"app": name}},
                "spec": {
                    "nodeName": "demo",
                    "containers": [
                        {
                            "name": "work",
                            "livenessProbe": probe,
                            "readinessProbe": probe,
                        }
                    ],
                },
                "status": {
                    "containerStatuses": [
                        {
                            "ready": True,
                            "restartCount": 0,
                            "name": "work",
                            "state": {"running": {"startedAt": started}},
                        }
                    ],
                    "conditions": [
                        {
                            "type": "Ready",
                            "status": "True",
                            "lastTransitionTime": started,
                        }
                    ],
                },
            }
        )
    return {
        "resources": {"pods": pods},
        "logs": {pod["metadata"]["name"] + " work": "data" for pod in pods},
    }


@pytest.mark.parametrize(
    "bad", ["node", "start", "probe", "restart", "uid", "duplicate"]
)
def test_same_instance(bad):
    x = installation()
    start = p.timestamp_ns("2026-01-01T00:00:01Z")
    assert len(p.logs(x, start)) == 3
    pod = x["resources"]["pods"][0]
    if bad == "node":
        pod["spec"]["nodeName"] = "another"
    if bad == "start":
        start -= p.NS
    if bad == "probe":
        pod["spec"]["containers"][0]["livenessProbe"]["periodSeconds"] = 12
    if bad == "restart":
        pod["status"]["containerStatuses"][0]["restartCount"] = 1
    if bad == "uid":
        pod["metadata"]["uid"] = "frontend"
    if bad == "duplicate":
        x["resources"]["pods"].append(pod)
    with pytest.raises(ValueError):
        p.logs(x, start)
