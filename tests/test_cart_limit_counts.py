import json

import pytest

from scripts import cart_limit_counts as c

NS = "sop-copy-012301230123"
UID = "01234567-0123-4567-89ab-0123456789ab"
TOKEN = "b" * 64


@pytest.mark.parametrize("limit", ["30m", "300m"])
def test_groups_from_identity(limit):
    name = "cartservice-abc123456-a1b2c"
    res = {"requests": {"cpu": "30m"}, "limits": {"cpu": limit}}
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": name,
            "namespace": NS,
            "uid": UID,
            "labels": {**c.incident_copy.labels(NS), "app": c.CPU},
        },
        "spec": {
            "nodeName": c.ctrl.NODE,
            "containers": [
                {
                    "name": "server",
                    "resources": res,
                    "env": [{"name": "RELEASE_TAG", "value": c.config.RELEASE}],
                }
            ],
        },
        "status": {
            "phase": "Running",
            "hostIP": "local",
            "containerStatuses": [
                {
                    "name": "server",
                    "ready": True,
                    "resources": res,
                    "restartCount": 0,
                    "state": {"running": {}},
                    "containerID": "containerd://" + TOKEN,
                }
            ],
        },
    }
    parent = c.PREFIX + UID.replace("-", "_") + ".slice"
    group = parent + "/cri-containerd-" + TOKEN + ".scope"
    labels = f'container="server",id="{group}",namespace="{NS}",pod="{name}"'
    page = "\n".join(
        m + "{" + labels + "} 22 1730000000000"
        for m in (c.metrics.PERIODS, c.metrics.THROTTLED, c.metrics.USAGE)
    )
    assert c.groups(NS, pod, limit, page) == {
        "leaf": "/sys/fs/cgroup" + group,
        "parent": "/sys/fs/cgroup" + parent,
    }
    for bad in (
        page.replace(TOKEN, "a" * 64),
        page.replace(parent, "/extra" + parent),
        page.replace(NS, "boutique"),
    ):
        with pytest.raises(ValueError):
            c.groups(NS, pod, limit, bad)


def test_counters():
    raw = (
        "3000 100000\nnr_periods 22\nnr_throttled 11\nusage_usec 111\nthrottled_usec 99"
    )
    assert c.counters(raw, "30m") == [3000, 100000, 11, 22, 111, 99]
    with pytest.raises(ValueError):
        c.counters(raw, "300m")
    for bad in (
        raw + "\nnr_periods 9",
        raw.replace("22", "9"),
        raw.replace("100000", "10000"),
    ):
        with pytest.raises(ValueError):
            c.counters(bad, "30m")


def test_health():
    pod = {
        "metadata": {
            "namespace": NS,
            "name": "rec",
            "uid": UID,
            "labels": {**c.incident_copy.labels(NS), "app": c.TARGET},
        },
        "status": {"containerStatuses": [{"name": "server", "restartCount": 0}]},
    }

    def line(kind, result="successful"):
        return (
            'prober_probe_total{container="server",namespace="'
            + NS
            + '",pod="rec",pod_uid="'
            + UID
            + '",probe_type="'
            + kind
            + '",result="'
            + result
            + '"} 12\n'
        )

    page = (
        "process_start_time_seconds 1234\n"
        + line("Liveness")
        + line("Readiness")
        + line("Readiness", "failed")
    )
    assert c.health(NS, pod, page) == {
        "epoch": "1234",
        "Liveness": [12, 0, 0],
        "Readiness": [12, 12, 0],
    }
    for bad in (
        page + line("Liveness"),
        page.replace(UID, "earlier"),
        page.replace("Readiness", "bad"),
    ):
        with pytest.raises(ValueError):
            c.health(NS, pod, bad)


def test_traffic():
    rows = [
        ("/cart", "GET", 200, 380),
        ("/cart", "POST", 302, 12),
        ("/cart/checkout", "POST", 502, 50),
        ("/product/test", "GET", 200, 110),
    ]
    raw = "\n".join(
        json.dumps(
            {
                "http.req.method": m,
                "http.req.path": p,
                "http.resp.status": s,
                "http.resp.took_ms": t,
                "message": "request complete",
                "session": "private",
            }
        )
        for p, m, s, t in rows
    )
    assert c.traffic(raw) == {
        "total": 4,
        "slow": 2,
        "products": 1,
        "failed": 1,
        "GET": [[200, 380]],
        "POST": [[302, 12]],
    }
