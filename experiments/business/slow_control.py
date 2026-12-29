"""Read-only safety checks and per-block comparisons for the local FL04 replica."""

import re
from decimal import Decimal
from ipaddress import IPv4Address, IPv4Network

from experiments.business import incident_copy
from scripts.incident_failure_bounds import series
from triage.log_time import NS, timestamp_ns

ORDER = "ABDCCDBA"
LABEL = "139:"
NODE = "sop-lab-2-control-plane"


def require(valid):
    if not valid:
        raise ValueError("unverified replica control")


def destination(ns, pod, all_pods, uid):
    md = pod["metadata"]
    status = pod["status"]
    address = status["podIP"]
    require(
        md["namespace"] == ns
        and md["uid"] == uid
        and uid
        and not md.get("deletionTimestamp")
        and md["labels"].items() >= incident_copy.labels(ns).items()
        and md["labels"]["app"] == "productcatalogservice"
        and not pod["spec"].get("hostNetwork")
        and pod["spec"]["nodeName"] == NODE
        and IPv4Address(address) in IPv4Network("10.244.0.0/24")
        and status["phase"] == "Running"
        and len(status["containerStatuses"]) == 1
        and status["containerStatuses"][0]["ready"]
        and [
            p["metadata"]["uid"]
            for p in all_pods
            if p["status"].get("podIP") == address
        ]
        == [uid]
    )
    return address


def endpoint(address, routes, link, queues, active):
    (route,) = routes
    (adapter,) = link
    (queue,) = queues
    dev = route["dev"]
    require(
        route["dst"] == address
        and route["scope"] == "host"
        and "gateway" not in route
        and re.fullmatch(r"veth[a-f0-9]{8}", dev)
        and adapter["ifname"] == dev
        and adapter["linkinfo"]["info_kind"] == "veth"
        and adapter["operstate"] == "UP"
        and queue["root"] is True
        and (queue["kind"], queue["handle"])
        == (("netem", LABEL) if active else ("noqueue", "0:"))
    )
    return dev, adapter["ifindex"], adapter["address"]


def background(text, start, end):
    """Interior span of printed Locust totals, not a rate for all traffic."""
    left, right = timestamp_ns(start), timestamp_ns(end)
    inside = [p for p in series(text, True) if left <= p.t < right]
    require(len(inside) >= 2)
    a, b = inside[0], inside[-1]
    require(a.t - left < 5 * NS and right - b.t < 5 * NS and b.t > a.t)
    return {"count": b.n - a.n, "failed": b.fails - a.fails, "span_ns": b.t - a.t}


def factors(letter):
    require(letter in set(ORDER))
    return ("25m" if letter in "BD" else "200m"), letter in "CD"


def contrasts(rows):
    require([r["arm"] for r in rows] == list(ORDER))
    changes = []
    eligible = True
    for block in (rows[:4], rows[4:]):
        by_arm = {r["arm"]: r["median_ms"] for r in block}
        eligible &= all(
            r["valid"] and r["verified"] and r["background"] is not None for r in block
        )
        changes.append(
            {
                x + "-" + y: (
                    float(Decimal(str(by_arm[x])) - Decimal(str(by_arm[y])))
                    if by_arm[x] is not None and by_arm[y] is not None
                    else None
                )
                for x, y in ("BA", "CA", "DB", "DC")
            }
        )
    return {
        "eligible": eligible,
        "differences_ms": changes,
        "pass": eligible
        and all(v is not None and v >= 50 for d in changes for v in d.values()),
    }
