"""Synthetic kubelet observations for the isolated recommendation worker."""

import pytest

from scripts.worker_readiness_sample import counters, events

TARGET = ("lab", "recommendation", "uid-one")
HEALTH = "Readiness probe failed: timeout: health rpc did not complete within 1s"
CONNECT = (
    'Readiness probe failed: timeout: failed to connect service "127.0.0.1:8080" '
    "within 1s: context deadline exceeded"
)


def line(value="12", result="successful", **changes):
    labels = {
        "namespace": "lab",
        "pod": "recommendation",
        "pod_uid": "uid-one",
        "probe_type": "Readiness",
        "container": "server",
        "result": result,
        **changes,
    }
    body = ",".join(f'{k}="{v}"' for k, v in labels.items() if v is not None)
    return f"prober_probe_total{{{body}}} {value}"


def test_only_readiness_on_server_with_matching_identity():
    page = "\n".join(
        [
            "# HELP prober_probe_total Number of probes",
            line(probe_type="Liveness"),
            line(container="reader"),
            line(namespace="elsewhere"),
            line(pod="other"),
            "process_start_time_seconds 1",
            line("1.2e1"),
        ]
    )
    assert counters(page, *TARGET) == {"success": 12, "failed": None, "unknown": None}
    page += "\n" + line("0", "failed") + "\n" + line("3", "unknown")
    assert counters(page, *TARGET) == {"success": 12, "failed": 0, "unknown": 3}


@pytest.mark.parametrize(
    "extra",
    [
        line(),
        line("1.5", "failed"),
        line("NaN", "unknown"),
        line("-1", "unknown"),
        line(str(2**53), "failed"),
        line(result="success"),
        line(result="failed", extra="x"),
        line(result="failed", pod_uid="uid-two"),
        line(result="unknown", pod_uid=None),
        line().replace("pod_uid=", 'pod_uid="uid-one",pod_uid='),
    ],
)
def test_refuses_conflicting_counters(extra):
    with pytest.raises(ValueError):
        counters(line() + "\n" + extra, *TARGET)


def test_no_implied_success():
    with pytest.raises(ValueError):
        counters(line("1", "failed"), *TARGET)


def event(event_uid="e1", message=HEALTH, **changes):
    return {
        "metadata": {"uid": event_uid, "namespace": "lab"},
        "involvedObject": {
            "kind": "Pod",
            "namespace": "lab",
            "name": "recommendation",
            "uid": "uid-one",
            "fieldPath": "spec.containers{server}",
        },
        "source": {"component": "kubelet"},
        "type": "Warning",
        "reason": "Unhealthy",
        "message": message,
        "count": 1,
        **changes,
    }


def test_raw_messages_and_series_totals():
    items = [
        event(count=2),
        event("e2", HEALTH + ": context deadline exceeded", series={"count": 4}),
        event("e3", CONNECT, count=None, series={"count": 3}),
        event("e4", "Readiness probe failed: unhealthy", count=5),
        event("e5", HEALTH.replace("1s", "1s2ms")),
        event("e6", "Readiness probe failed: remote reported " + CONNECT),
    ]
    assert events(iter(items), *TARGET) == {"health": 6, "connect": 3, "other": 7}


def test_ignores_unrelated_events():
    obj = event()["involvedObject"]
    items = [
        event(message=HEALTH.replace("Readiness", "Liveness")),
        event(involvedObject={**obj, "fieldPath": "spec.containers{reader}"}),
        event(involvedObject={**obj, "kind": "Deployment"}),
        event(involvedObject={**obj, "name": "other", "uid": "different"}),
        event(source={"component": "another"}),
        event(reason="BackOff"),
        event(type="Normal"),
    ]
    assert events(items, *TARGET) == {"health": 0, "connect": 0, "other": 0}


@pytest.mark.parametrize(
    "change",
    [
        {"uid": "stale"},
        {"uid": None},
        {"name": "other"},
        {"namespace": "other"},
        {"fieldPath": None},
    ],
)
def test_conflicting_or_missing_pod_identity(change):
    row = event()
    row["involvedObject"].update(change)
    with pytest.raises(ValueError):
        events([row], *TARGET)


@pytest.mark.parametrize(
    "change",
    [
        {"series": {}},
        {"series": {"count": None}},
        {"series": {"count": True}},
        {"series": {"count": 0}},
        {"count": 0},
        {"count": -1},
        {"count": False},
        {"count": None},
        {"count": 1.5},
        {"count": "2"},
        {"metadata": {}},
        {"metadata": {"uid": "e", "namespace": "other"}},
        {"apiVersion": "events.k8s.io/v1"},
    ],
)
def test_rejects_unbound_event_or_count(change):
    with pytest.raises(ValueError):
        events([event(**change)], *TARGET)


def test_never_double_counts_missing_or_duplicate_receipts():
    row = event()
    del row["count"]
    with pytest.raises(ValueError):
        events([row], *TARGET)
    with pytest.raises(ValueError, match="duplicate"):
        events([event(), event(message=CONNECT)], *TARGET)
