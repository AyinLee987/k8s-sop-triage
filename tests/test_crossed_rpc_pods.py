"""Offline R176 manifest and identity checks. No cluster required."""

import ast
import inspect
from copy import deepcopy

import pytest

from experiments.business import crossed_rpc_pods as rpc
from experiments.business import crossed_rpc_worker, incident_copy, slow_control

NS = "sop-copy-0123456789ab"
IPS = ("10.244.0.121", "10.244.0.122")
ORIGIN = 123456789000


def wanted(role, path="currency", count=24):
    if role in "AB":
        return rpc.client(NS, role, path, IPS, ORIGIN, count)
    return rpc.server(NS, role, path, 0, role == "X", count)


def test_restricted_namespace_and_independent_templates():
    ns = rpc.namespace(NS)
    assert ns["metadata"]["labels"] == {
        **incident_copy.labels(NS),
        "pod-security.kubernetes.io/enforce": "restricted",
    }
    ns["metadata"]["name"] = "changed"
    assert rpc.namespace(NS)["metadata"]["name"] == NS
    pod = wanted("Y")
    pod["spec"]["containers"][0]["resources"]["requests"]["cpu"] = "changed"
    assert (
        wanted("Y")["spec"]["containers"][0]["resources"]["requests"]["cpu"] == "100m"
    )


@pytest.mark.parametrize(
    "path,port,pause", [("currency", 7000, 157), ("catalog", 3550, 181)]
)
@pytest.mark.parametrize("role", list("ABXY"))
@pytest.mark.parametrize("count", [3, 24])
def test_manifests_and_standalone_command(path, port, pause, role, count):
    is_client = role in "AB"
    delay = pause if role == "Y" else 0
    pod = (
        rpc.server(NS, role, path, delay, False, count)
        if delay
        else wanted(role, path, count)
    )
    assert pod["metadata"]["name"] == "rpc-" + role.lower()
    assert pod["metadata"]["namespace"] == NS
    tags = pod["metadata"]["labels"]
    assert tags == {
        **incident_copy.labels(NS),
        "app": "rpc-client" if is_client else rpc.PATHS[path][0],
        "route": role,
    }
    spec = pod["spec"]
    assert spec["restartPolicy"] == "Never" and spec["activeDeadlineSeconds"] == 280
    assert spec["automountServiceAccountToken"] is spec["enableServiceLinks"] is False
    assert not any(
        k in spec
        for k in ("hostNetwork", "volumes", "initContainers", "serviceAccountName")
    )
    assert spec["securityContext"]["runAsNonRoot"] is True
    *stock, worker = spec["containers"]
    assert worker["name"] == ("client" if is_client else "relay")
    assert worker["image"] == rpc.catalog_live_client.IMAGE
    assert (
        worker["imagePullPolicy"] == "Never"
        and worker["securityContext"]["allowPrivilegeEscalation"] is False
    )
    assert worker["resources"] == {
        "requests": {"cpu": "200m", "memory": "256Mi"},
        "limits": {"cpu": "1000m", "memory": "384Mi"},
    }
    *args, code = worker["command"]
    assert args == ["python", "-B", "-u", "-c"]
    assert code.startswith(inspect.getsource(crossed_rpc_worker.run))
    command = ast.parse(code).body[-1].value
    assert command.func.id == "run"
    assert [ast.literal_eval(x) for x in command.args] == [
        role,
        path,
        IPS if is_client else (),
        ORIGIN if is_client else 0,
        delay,
        count,
    ]
    if is_client:
        assert not stock
    else:
        (original,) = stock
        assert original["image"].endswith("/" + rpc.PATHS[path][0] + ":v0.10.3")
        assert (
            original["readinessProbe"]
            == original["livenessProbe"]
            == {"grpc": {"port": port}}
        )
        assert original["startupProbe"] == {
            "grpc": {"port": port},
            "periodSeconds": 2,
            "failureThreshold": 75,
        }
        assert original["resources"]["limits"]["cpu"] == (
            "20m" if role == "X" else "200m"
        )
        assert original["resources"]["requests"]["cpu"] == (
            "20m" if role == "X" else "100m"
        )
        assert worker["ports"][0]["containerPort"] == 17070


@pytest.mark.parametrize(
    "field,invalid",
    [
        ("ns", "boutique"),
        ("role", "X"),
        ("path", "service"),
        ("origin", 0),
        ("origin", True),
        ("count", 4),
        ("count", 3.0),
        ("ips", (IPS[0], IPS[0])),
        ("ips", (IPS[0], "127.0.0.1")),
        ("ips", (IPS[0], "10.244.0.1")),
        ("ips", (IPS[0], "10.244.0.255")),
        ("ips", list(IPS)),
        ("ips", ("bad",)),
        ("ips", ("10.244.0.8", 1)),
    ],
)
def test_invalid_clients(field, invalid):
    params = {
        "ns": NS,
        "role": "A",
        "path": "currency",
        "ips": IPS,
        "origin": ORIGIN,
        "count": 24,
    }
    params[field] = invalid
    with pytest.raises(ValueError):
        rpc.client(**params)


@pytest.mark.parametrize(
    "field,invalid",
    [
        ("ns", "boutique"),
        ("role", "B"),
        ("path", "payment"),
        ("pause", 181),
        ("pause", True),
        ("count", 4),
        ("count", 3.0),
        ("low", 1),
    ],
)
def test_invalid_servers(field, invalid):
    params = {
        "ns": NS,
        "role": "X",
        "path": "currency",
        "pause": 0,
        "low": False,
        "count": 24,
    }
    params[field] = invalid
    with pytest.raises(ValueError):
        rpc.server(**params)


def reply(manifest):
    live = deepcopy(manifest)
    live.pop("kind")
    live.pop("apiVersion")
    role = live["metadata"]["labels"]["route"]
    live["metadata"]["uid"] = "instance-" + role
    addr = "10.244.0." + str(121 + "XYAB".index(role))
    spec = live["spec"]
    spec.update(
        nodeName=slow_control.NODE,
        serviceAccountName="default",
        serviceAccount="default",
        dnsPolicy="ClusterFirst",
    )
    statuses = []
    for row in spec["containers"]:
        row.update(
            terminationMessagePolicy="File",
            terminationMessagePath="/dev/termination-log",
        )
        if row["resources"]["limits"]["cpu"] == "1000m":
            row["resources"]["limits"]["cpu"] = "1"
        for port in row.get("ports", []):
            port["protocol"] = "TCP"
        for key in rpc.PROBES & row.keys():
            row[key]["grpc"]["service"] = ""
            row[key].update(timeoutSeconds=1, successThreshold=1)
            row[key].setdefault("failureThreshold", 3)
            row[key].setdefault("periodSeconds", 10)
        statuses.append(
            {
                "name": row["name"],
                "imageID": "pinned-" + row["name"],
                "containerID": "instance-" + role + "-" + row["name"],
                "ready": True,
                "started": True,
                "restartCount": 0,
                "state": {"running": {}},
                "resources": deepcopy(row["resources"]),
                "allocatedResources": deepcopy(row["resources"]["requests"]),
            }
        )
    live["status"] = {
        "phase": "Running",
        "conditions": [{"type": "Ready", "status": "True"}],
        "podIP": addr,
        "podIPs": [{"ip": addr}],
        "containerStatuses": statuses[::-1],
    }
    return live


@pytest.mark.parametrize("role", list("ABXY"))
def test_admission_defaults_and_reordered_statuses(role):
    inventory = [reply(wanted(k)) for k in "ABXY"]
    pod = deepcopy(inventory["ABXY".index(role)])
    pod.update(kind="Pod", apiVersion="v1")
    assert (
        rpc.verify(NS, wanted(role), pod, iter(inventory), "instance-" + role)
        == pod["status"]["podIP"]
    )


def test_disposable_node_is_explicit_and_must_match_both_reads():
    node = "sop-rpc-0123456789ab-control-plane"
    desired = wanted("X")
    live = reply(desired)
    live["spec"]["nodeName"] = node
    member = deepcopy(live)
    uid = live["metadata"]["uid"]
    assert rpc.verify(NS, desired, live, [member], uid, node=node) == IPS[0]
    with pytest.raises(ValueError):
        rpc.verify(NS, desired, live, [member], uid)
    member["spec"]["nodeName"] = "sop-rpc-abcdef012345-control-plane"
    for pod, other in ((live, member), (member, live)):
        with pytest.raises(ValueError):
            rpc.verify(NS, desired, pod, [other], uid, node=node)


@pytest.mark.parametrize(
    "node",
    [
        None,
        "other",
        "sop-rpc-0123456789a-control-plane",
        "sop-rpc-0123456789abc-control-plane",
        "sop-rpc-0123456789AB-control-plane",
        "sop-rpc-0123456789ag-control-plane",
        "sop-rpc-0123456789ab-control-plane\n",
        "sop-rpc-0123456789ab-worker",
    ],
)
def test_matching_untrusted_node_does_not_bypass_validation(node):
    desired = wanted("A")
    live = reply(desired)
    live["spec"]["nodeName"] = node
    with pytest.raises(ValueError):
        rpc.verify(NS, desired, live, [live], "instance-A", node=node)


@pytest.mark.parametrize(
    "key,value",
    [
        ("metadata.namespace", "boutique"),
        ("metadata.labels.route", "Y"),
        ("metadata.name", "rpc-y"),
        ("metadata.deletionTimestamp", "now"),
        ("metadata.uid", "other"),
        ("metadata.ownerReferences", [{}]),
        ("spec.nodeName", "foreign"),
        ("spec.hostNetwork", True),
        ("spec.volumes", [{}]),
        ("spec.restartPolicy", "Always"),
        ("spec.securityContext.runAsUser", 0),
        ("spec.automountServiceAccountToken", True),
        ("spec.serviceAccountName", "other"),
        ("spec.containers.0.resources.limits.cpu", "200m"),
        ("spec.containers.0.livenessProbe.grpc.port", 17070),
        ("spec.containers.0.readinessProbe.grpc.service", "other"),
        ("spec.containers.0.startupProbe.timeoutSeconds", 2),
        ("spec.containers.0.ports.0.hostPort", 7000),
        ("spec.containers.1.ports.0.containerPort", 7000),
        ("spec.containers.1.securityContext.privileged", True),
        ("spec.containers.1.command", ["other"]),
        ("spec.containers.1.args", ["other"]),
        ("spec.containers.1.volumeMounts", [{}]),
        ("spec.containers.0.image", "other"),
        ("status.podIP", "10.244.0.124"),
        ("status.conditions.0.status", "False"),
        ("status.containerStatuses.0.restartCount", 1),
        ("status.containerStatuses.1.restartCount", False),
        ("status.containerStatuses.0.name", "server"),
        ("status.containerStatuses.0.imageID", "changed"),
        ("status.containerStatuses.1.containerID", "changed"),
        ("status.containerStatuses.1.ready", False),
        ("status.containerStatuses.0.allocatedResources.cpu", "300m"),
    ],
)
def test_refuse_changes_on_either_read(key, value):
    desired = wanted("X")
    live = reply(desired)
    other = deepcopy(live)
    obj = other
    *steps, last = key.split(".")
    for sub in steps:
        obj = obj[int(sub) if sub.isdigit() else sub]
    obj[last] = value
    for pod, member in ((live, other), (other, live)):
        with pytest.raises(ValueError):
            rpc.verify(NS, desired, pod, [member], "instance-X")


@pytest.mark.parametrize(
    "bad", ["primary", "secondary", "unknown", "duplicate", "uid", "command"]
)
def test_client_rejects_conflicting_targets_or_changed_command(bad):
    desired = wanted("A")
    live = reply(desired)
    other = reply(wanted("Y"))
    uid = "instance-A"
    target = live["status"]["podIP"]
    if bad == "primary":
        other["status"]["podIP"] = target
    if bad == "secondary":
        other["status"]["podIPs"].append({"ip": target})
    if bad == "unknown":
        other = reply(wanted("X"))
    if bad == "duplicate":
        other["metadata"]["uid"] = uid
    if bad == "uid":
        uid = "different"
    if bad == "command":
        for obj in (desired, live):
            obj["spec"]["containers"][0]["command"][-1] += "\nprint(1)"
    with pytest.raises(ValueError):
        rpc.verify(
            NS, desired, live, [other] if bad == "unknown" else [live, other], uid
        )
