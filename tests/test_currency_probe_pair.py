"""R173 currency pair. Synthetic API responses only."""

from copy import deepcopy

import pytest

from experiments.business import currency_probe_pair as pair
from experiments.business import incident_copy, slow_control

NS = "sop-copy-0123456789ab"


@pytest.fixture(scope="module")
def groups():
    return {b: pair.render(NS, b) for b in (1, 2)}


def test_only_quota_changes(groups):
    (source,) = (
        o["spec"]["template"]["spec"]["containers"][0]
        for o in incident_copy.render(NS)[1]
        if o["kind"] == "Deployment" and o["metadata"]["name"] == "currencyservice"
    )
    assert pair.PODS == {"A": "currency-a", "B": "currency-b"}
    assert pair.QUOTAS == {1: {"A": 200, "B": 25}, 2: {"A": 25, "B": 200}}
    for batch, (namespace, pods) in groups.items():
        assert namespace["metadata"] == {
            "name": NS,
            "labels": {
                **incident_copy.labels(NS),
                "pod-security.kubernetes.io/enforce": "restricted",
            },
        }
        for side, pod in zip("AB", pods, strict=True):
            assert pod["kind"] == "Pod"
            assert pod["metadata"]["name"] == pair.PODS[side]
            assert pod["metadata"]["labels"]["route"] == side
            spec = pod["spec"]
            assert (
                spec["automountServiceAccountToken"] is False
                and spec["enableServiceLinks"] is False
            )
            assert spec["restartPolicy"] == "Never" and "serviceAccountName" not in spec
            stock = deepcopy(source)
            if pair.QUOTAS[batch][side] == 25:
                stock["resources"]["requests"]["cpu"] = stock["resources"]["limits"][
                    "cpu"
                ] = "25m"
            stock["startupProbe"] = {
                "grpc": {"port": 7000},
                "periodSeconds": 2,
                "failureThreshold": 75,
            }
            assert spec["containers"] == [stock]
            assert stock["image"].endswith("/currencyservice:v0.10.3")


@pytest.mark.parametrize(
    "ns,batch", [("boutique", 1), (NS, 0), (NS, True), (NS, 2.0), (NS, 3)]
)
def test_reject_bad_design(ns, batch):
    with pytest.raises(ValueError):
        pair.render(ns, batch)


def replies(pods):
    live = deepcopy(pods)
    for i, pod in enumerate(live):
        pod.pop("kind")
        pod.pop("apiVersion")
        pod["metadata"]["uid"] = f"replica-{i}"
        spec = pod["spec"]
        spec.update(
            nodeName=slow_control.NODE,
            serviceAccountName="default",
            dnsPolicy="ClusterFirst",
            schedulerName="default-scheduler",
        )
        (server,) = spec["containers"]
        server["ports"][0]["protocol"] = "TCP"
        for key in pair.PROBES:
            probe = server[key]
            probe["grpc"]["service"] = ""
            probe.update(timeoutSeconds=1, successThreshold=1)
            probe.setdefault("periodSeconds", 10)
            probe.setdefault("failureThreshold", 3)
        ip = f"10.244.0.{i + 71}"
        pod["status"] = {
            "podIP": ip,
            "podIPs": [{"ip": ip}],
            "phase": "Running",
            "conditions": [{"type": "Ready", "status": "True"}],
            "containerStatuses": [
                {
                    "name": "server",
                    "ready": True,
                    "started": True,
                    "restartCount": 0,
                    "containerID": f"container-{i}",
                    "imageID": "pinned",
                    "resources": deepcopy(server["resources"]),
                    "allocatedResources": deepcopy(server["resources"]["requests"]),
                }
            ],
        }
    return live


def test_batch_identity_with_admission_defaults(groups):
    for batch, (_, pods) in groups.items():
        records = replies(pods)
        for i, side in enumerate("AB"):
            obj = deepcopy(records[i])
            obj.update(kind="Pod", apiVersion="v1")
            assert (
                pair.verify(NS, batch, side, obj, iter(records), f"replica-{i}")
                == f"10.244.0.{i + 71}"
            )
            for args in (
                (batch, side, "recreated"),
                (3 - batch, side, f"replica-{i}"),
                (True, side, f"replica-{i}"),
                (batch, "X", f"replica-{i}"),
            ):
                with pytest.raises(ValueError):
                    pair.verify(NS, args[0], args[1], obj, records, args[2])


@pytest.mark.parametrize(
    "path,value",
    [
        ("metadata.name", "currency-b"),
        ("metadata.namespace", "boutique"),
        ("metadata.labels.route", "B"),
        ("metadata.uid", "changed"),
        ("metadata.deletionTimestamp", "now"),
        ("spec.nodeName", "other"),
        ("spec.hostNetwork", True),
        ("spec.automountServiceAccountToken", True),
        ("spec.securityContext.runAsUser", 0),
        ("spec.initContainers", [{}]),
        ("spec.volumes", [{}]),
        ("spec.containers.0.image", "other"),
        ("spec.containers.0.resources.limits.cpu", "25m"),
        ("spec.containers.0.resources.requests.cpu", "25m"),
        ("spec.containers.0.securityContext.privileged", True),
        ("spec.containers.0.env", []),
        ("spec.containers.0.command", ["other"]),
        ("spec.containers.0.ports.0.containerPort", 7001),
        ("spec.containers.0.startupProbe.failureThreshold", 2),
        ("spec.containers.0.livenessProbe.timeoutSeconds", 2),
        ("spec.containers.0.readinessProbe.grpc.port", 7001),
        ("spec.containers.0.livenessProbe.grpc.service", "other"),
        ("spec.containers.0.livenessProbe.httpGet", {}),
        ("status.containerStatuses.0.ready", False),
        ("status.containerStatuses.0.restartCount", 1),
        ("status.containerStatuses.0.restartCount", False),
        ("status.containerStatuses.0.resources.limits.cpu", "25m"),
        ("status.conditions.0.status", "False"),
        ("status.podIPs", [{"ip": "10.244.0.73"}]),
    ],
)
def test_refuse_changes_on_either_read(groups, path, value):
    records = replies(groups[1][1])
    first = deepcopy(records[0])
    row = records[0]
    *steps, field = path.split(".")
    for step in steps:
        row = row[int(step) if step.isdigit() else step]
    row[field] = value
    for target in (first, records[0]):
        with pytest.raises(ValueError):
            pair.verify(NS, 1, "A", target, records, "replica-0")


@pytest.mark.parametrize(
    "failure", ["primary", "secondary", "uid", "missing", "bridge", "external"]
)
def test_unbound_address(groups, failure):
    records = replies(groups[1][1])
    pod, other = records
    if failure == "primary":
        other["status"]["podIP"] = pod["status"]["podIP"]
    elif failure == "secondary":
        other["status"]["podIPs"].append({"ip": pod["status"]["podIP"]})
    elif failure == "uid":
        other["metadata"]["uid"] = "replica-0"
    elif failure == "missing":
        records.remove(pod)
    else:
        ip = "10.244.0.1" if failure == "bridge" else "10.244.1.10"
        pod["status"].update(podIP=ip, podIPs=[{"ip": ip}])
    with pytest.raises(ValueError):
        pair.verify(NS, 1, "A", pod, records, "replica-0")
