import pytest

from experiments.business import slow_control as c
from scripts.incident_failure_bounds import locust


def test_link():
    dev = "veth123456ab"
    addr = "10.244.0.42"
    paths = [{"dst": addr, "scope": "host", "dev": dev}]
    links = [
        {
            "ifname": dev,
            "ifindex": 88,
            "address": "mac",
            "operstate": "UP",
            "linkinfo": {"info_kind": "veth"},
        }
    ]
    queues = [{"root": True, "kind": "noqueue", "handle": "0:"}]
    assert c.endpoint(addr, paths, links, queues, False) == (dev, 88, "mac")
    delayed = [{"root": True, "kind": "netem", "handle": c.LABEL}]
    assert c.endpoint(addr, paths, links, delayed, True) == (dev, 88, "mac")
    for arg in (
        ("10.244.0.22", paths, links, queues, False),
        (addr, paths, links, delayed, False),
        (addr, paths, links, queues, True),
        (addr, paths, links, queues * 2, False),
        (addr, [dict(paths[0], gateway="10.244.0.1")], links, queues, False),
    ):
        with pytest.raises(ValueError):
            c.endpoint(*arg)


def test_pod_only():
    ns = "sop-copy-001122334455"
    uid = "unit"
    pod = {
        "metadata": {
            "uid": uid,
            "namespace": ns,
            "labels": dict(c.incident_copy.labels(ns), app="productcatalogservice"),
        },
        "spec": {"nodeName": c.NODE},
        "status": {
            "podIP": "10.244.0.42",
            "phase": "Running",
            "containerStatuses": [{"ready": True}],
        },
    }
    assert c.destination(ns, pod, [pod], uid) == "10.244.0.42"
    for arg in (
        (ns, pod, [pod, pod], uid),
        (ns, pod, [pod], "old"),
        ("boutique", pod, [pod], uid),
    ):
        with pytest.raises(ValueError):
            c.destination(*arg)


def test_summary():
    rows = [
        {
            "arm": letter,
            "median_ms": {"A": 10, "B": 60, "C": 75, "D": 125}[letter],
            "valid": True,
            "verified": True,
            "background": {},
        }
        for letter in c.ORDER
    ]
    assert c.contrasts(rows)["pass"]
    rows[5]["median_ms"] = 124.99
    assert not c.contrasts(rows)["pass"]
    assert c.contrasts(rows)["eligible"]
    rows[5]["median_ms"] = 125
    rows[2]["valid"] = False
    assert not c.contrasts(rows)["pass"]
    with pytest.raises(ValueError):
        c.contrasts(rows[1:])


def test_interior_totals():
    def t(i):
        return f"2026-01-02T00:00:{i:02d}Z"

    body = "\n".join(
        t(i)
        + " "
        + locust._format(
            "",
            "Aggregated",
            str(10 + i),
            "0(0.00%)",
            "6",
            "2",
            "11",
            "4",
            "1.00",
            "0.00",
        )
        for i in range(0, 14, 2)
    )
    assert c.background(body, t(1), t(12)) == {
        "count": 8,
        "failed": 0,
        "span_ns": 8 * 10**9,
    }
    with pytest.raises(ValueError):
        c.background(body, t(0), t(24))
