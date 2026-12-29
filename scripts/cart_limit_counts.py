"""R174. Verify quota counters and health outcomes for the isolated FL08 copy."""

from __future__ import annotations

import json
import re

from experiments.business import (
    cart_limit_copy as config,
)
from experiments.business import (
    incident_copy,
)
from experiments.business import (
    slow_control as ctrl,
)
from scripts import (
    paired_cfs as pairs,
)
from scripts import (
    pod_metrics as metrics,
)
from scripts import (
    retrans_visibility as expo,
)
from scripts.checkout_resource_direct import PREFIX

ORDER = "ABBABAAB"
QUOTA = {"30m": 3000, "300m": 30000}
TARGET = "recommendationservice"
CPU = "cartservice"
TYPES = ("Liveness", "Readiness")
RESULTS = ("successful", "failed", "unknown")


def require(ok):
    if not ok:
        raise ValueError("inconsistent FL08 replica observation")


def groups(ns, pod, limit, page):
    """Construct CPU paths from local identity and cross-check cAdvisor."""
    require(config.state(pod, limit))
    meta = pod["metadata"]
    require(meta["namespace"] == ns and pod["spec"]["nodeName"] == ctrl.NODE)
    name, uid = meta["name"], meta["uid"]
    host = pod["status"]["hostIP"]
    cid = pod["status"]["containerStatuses"][0]["containerID"]
    inventory = [
        {
            "host": host,
            "name": name,
            "uid": uid,
            "containers": ["server"],
            "limited": ["server"],
            "instances": [["server", cid, 0]],
        }
    ]
    index = pairs._index((inventory, {host: page}), ns)
    identity, row = pairs._read(index, name, "server")
    require(identity == (host, uid, cid, 0, True))
    require(re.fullmatch("[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", uid))
    require(re.fullmatch("containerd://[a-f0-9]{64}", cid))
    group = (
        PREFIX
        + uid.replace("-", "_")
        + ".slice/cri-containerd-"
        + cid.removeprefix("containerd://")
        + ".scope"
    )
    for metric in (metrics.PERIODS, metrics.THROTTLED):
        ((_, label, _, _),) = row.members[metric]
        require(group == label)
    root = "/sys/fs/cgroup" + group
    return {"leaf": root, "parent": root.rsplit("/", 1)[0]}


def counters(raw, limit):
    first, *lines = raw.splitlines()
    require(limit in QUOTA and first.split() == [str(QUOTA[limit]), "100000"])
    values = {}
    for line in lines:
        name, value = line.split()
        require(
            re.fullmatch("[a-z][a-z0-9_.]*", name)
            and re.fullmatch("[0-9]+", value)
            and name not in values
        )
        values[name] = int(value)
    names = ("nr_throttled", "nr_periods", "usage_usec", "throttled_usec")
    require(values.keys() >= set(names))
    require(values["nr_throttled"] <= values["nr_periods"])
    require(all(values[name] < 2**53 for name in names))
    return [QUOTA[limit], 100000, *(values[name] for name in names)]


def health(ns, pod, page):
    """Read UID-bearing success, failure and unknown series for each probe."""
    meta = pod["metadata"]
    require(meta["namespace"] == ns and meta["labels"]["app"] == TARGET)
    require(incident_copy.labels(ns).items() <= meta["labels"].items())
    (status,) = pod["status"]["containerStatuses"]
    require(status["name"] == "server" and status["restartCount"] == 0)
    (epoch,) = [
        s.split()[1]
        for s in page.splitlines()
        if s.startswith("process_start_time_seconds ")
    ]
    require(0 < float(epoch) < 2**53)
    samples = {}
    for line in page.splitlines():
        if not line.startswith("prober_probe_total{"):
            continue
        match = expo.SAMPLE.fullmatch(line)
        require(match)
        labels = expo.labels_of(match[2])
        if labels.get("namespace") != ns or labels.get("pod") != meta["name"]:
            continue
        kind, result = labels.pop("probe_type"), labels.pop("result")
        require(
            labels
            == {
                "namespace": ns,
                "pod": meta["name"],
                "pod_uid": meta["uid"],
                "container": "server",
            }
        )
        require(kind in TYPES and result in RESULTS and (kind, result) not in samples)
        require(re.fullmatch("[0-9]+", match[3]))
        samples[kind, result] = int(match[3])
    require(all(samples.get((kind, "successful"), 0) > 0 for kind in TYPES))
    return {
        "epoch": epoch,
        **{kind: [samples.get((kind, r), 0) for r in RESULTS] for kind in TYPES},
    }


def traffic(raw):
    """Only completed frontend calls, without customer identifiers or raw paths."""
    actions = {"POST": [], "GET": []}
    total = slow = products = failed = 0
    for line in raw.splitlines():
        if not line.startswith("{"):
            continue
        x = json.loads(line)
        if x.get("message") != "request complete":
            continue
        status, duration = x["http.resp.status"], x["http.resp.took_ms"]
        path, method = x["http.req.path"], x["http.req.method"]
        require(type(duration) is int and duration >= 0 and type(status) is int)
        total += 1
        slow += duration >= 110
        products += path.startswith("/product/") and status == 200
        failed += status >= 500
        if method in actions and path == "/cart":
            actions[method].append([status, duration])
    return dict(total=total, slow=slow, products=products, failed=failed, **actions)
