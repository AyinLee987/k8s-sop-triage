"""R176. Render and verify four isolated RPC Pods, without a cluster client."""

from __future__ import annotations

import ast
import inspect
import re
from copy import deepcopy
from functools import lru_cache
from ipaddress import IPv4Address

from experiments.business import (
    catalog_live_client,
    checkout_probe_pair,
    incident_copy,
    slow_control,
)
from experiments.business.incident_copy import require

NAMES = {role: "rpc-" + role.lower() for role in "ABXY"}
PATHS = {
    "currency": ("currencyservice", 7000, 157),
    "catalog": ("productcatalogservice", 3550, 181),
}
PROBES = {"livenessProbe", "readinessProbe", "startupProbe"}
WORKER_PORT = 17070


def matches_node(actual, *, node=slow_control.NODE):
    """Accept only the pinned lab or one explicitly selected disposable RPC node."""
    return (
        type(node) is str
        and type(actual) is str
        and actual == node
        and (
            node == slow_control.NODE
            or re.fullmatch(r"sop-rpc-[0-9a-f]{12}-control-plane", node) is not None
        )
    )


@lru_cache(maxsize=2)
def _sources(ns):
    space, items, *_ = incident_copy.render(ns)
    templates = {
        o["metadata"]["name"]: o["spec"]["template"]
        for o in items
        if o["kind"] == "Deployment"
        and o["metadata"]["name"] in {v[0] for v in PATHS.values()}
    }
    return space, templates


def namespace(ns):
    return deepcopy(_sources(ns)[0])


def _address(ip):
    require(type(ip) is str)
    address = IPv4Address(ip)
    require(address in catalog_live_client.NETWORK and 2 <= address.packed[-1] <= 254)
    return ip


def _worker(name, options):
    from experiments.business.crossed_rpc_worker import run

    script = inspect.getsource(run) + f"\nrun{options!r}\n"
    return {
        "name": name,
        "image": catalog_live_client.IMAGE,
        "imagePullPolicy": "Never",
        "command": ["python", "-B", "-u", "-c", script],
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "privileged": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        },
        "resources": {
            "requests": {"cpu": "200m", "memory": "256Mi"},
            "limits": {"cpu": "1000m", "memory": "384Mi"},
        },
    }


def _pod(ns, role, path, count):
    require(type(path) is str and path in PATHS)
    require(type(count) is int and count in (3, 24))
    app = PATHS[path][0]
    pod = {"apiVersion": "v1", "kind": "Pod", **deepcopy(_sources(ns)[1][app])}
    pod["metadata"].update(namespace=ns, name=NAMES[role])
    pod["metadata"]["labels"]["route"] = role
    spec = pod["spec"]
    spec.pop("serviceAccountName", None)
    spec.update(
        restartPolicy="Never", enableServiceLinks=False, activeDeadlineSeconds=280
    )
    require(
        spec["automountServiceAccountToken"] is False
        and not spec.get("volumes")
        and not spec.get("initContainers")
    )
    return pod


def server(ns, role, path, pause, low, count):
    """Retain the stock probes on the business port. The relay has its own port."""
    require(role in ("X", "Y") and type(role) is str)
    pod = _pod(ns, role, path, count)
    _, port, delay = PATHS[path]
    require(type(pause) is int and pause in (0, delay))
    require(type(low) is bool and not (low and pause))
    containers = pod["spec"]["containers"]
    (stock,) = containers
    resources = stock["resources"]
    require(
        stock["name"] == "server"
        and stock["imagePullPolicy"] == "Never"
        and stock["livenessProbe"]
        == stock["readinessProbe"]
        == {"grpc": {"port": port}}
        and resources["limits"]["cpu"] == "200m"
        and resources["requests"]["cpu"] == "100m"
    )
    if low:
        resources["limits"]["cpu"] = resources["requests"]["cpu"] = "20m"
    stock["startupProbe"] = {
        "grpc": {"port": port},
        "periodSeconds": 2,
        "failureThreshold": 75,
    }
    relay = _worker("relay", (role, path, (), 0, pause, count))
    relay["ports"] = [{"name": "forward", "containerPort": WORKER_PORT}]
    containers.append(relay)
    return pod


def client(ns, role, path, ips, origin, count):
    """The caller must have checked both server UIDs and pass IPs in X,Y order."""
    require(role in ("A", "B") and type(role) is str)
    require(
        type(ips) is tuple and len(ips) == 2 and _address(ips[0]) != _address(ips[1])
    )
    require(type(origin) is int and 0 < origin < 2**63)
    pod = _pod(ns, role, path, count)
    pod["metadata"]["labels"]["app"] = "rpc-client"
    pod["spec"]["containers"] = [_worker("client", (role, path, ips, origin, 0, count))]
    return pod


def _reference(ns, desired):
    """Rebuild the trusted template from the bounded worker argument tuple."""
    spec = desired["spec"]
    code = spec["containers"][-1]["command"][-1]
    args = code.splitlines()[-1]
    require(args.startswith("run(") and len(args) < 150)
    role, path, ips, origin, pause, count = ast.literal_eval(args[3:])
    if role in ("A", "B"):
        canonical = client(ns, role, path, ips, origin, count)
    else:
        low = spec["containers"][0]["resources"]["limits"]["cpu"] == "20m"
        canonical = server(ns, role, path, pause, low, count)
    require(canonical == desired)
    return canonical


def _quantity(resources):
    # The apiserver emits one CPU as "1" even for a template that requests "1000m".
    normalized = deepcopy(resources)
    if normalized["limits"]["cpu"] == "1":
        normalized["limits"]["cpu"] = "1000m"
    return normalized


def _container(actual, wanted, current):
    resources = wanted["resources"]
    require(
        current["name"] == actual["name"] == wanted["name"]
        and current["ready"] is True
        and current.get("started", True) is True
        and type(current["restartCount"]) is int
        and current["restartCount"] == 0
        and (
            "state" not in current or isinstance(current["state"].get("running"), dict)
        )
        and _quantity(current.get("resources", resources)) == resources
        and current.get("allocatedResources", resources["requests"])
        == resources["requests"]
        and _quantity(actual["resources"]) == resources
    )
    for field in ("containerID", "imageID"):
        require(type(current[field]) is str and current[field].strip())
    allowed = {"terminationMessagePath", "terminationMessagePolicy"}
    require(
        actual.keys() - allowed == wanted.keys()
        and actual.get("terminationMessagePath", "/dev/termination-log")
        == "/dev/termination-log"
        and actual.get("terminationMessagePolicy", "File") == "File"
    )
    for field in wanted.keys() - PROBES - {"ports", "resources"}:
        require(actual[field] == wanted[field])
    if "ports" in wanted:
        (port,) = actual["ports"]
        require(
            {"protocol": "TCP", **port} == {"protocol": "TCP", **wanted["ports"][0]}
        )
    for key in wanted.keys() & PROBES:
        probe = actual[key]
        require(
            probe.keys()
            <= {
                "grpc",
                "periodSeconds",
                "initialDelaySeconds",
                "timeoutSeconds",
                "failureThreshold",
                "successThreshold",
            }
        )
        require(probe["grpc"].keys() <= {"port", "service"})
        checkout_probe_pair._probe(probe, wanted[key])
    return current["containerID"], current["imageID"]


def _validate(pod, wanted, uid, *, node=slow_control.NODE):
    meta, spec, status = pod["metadata"], pod["spec"], pod["status"]
    md, original = wanted["metadata"], wanted["spec"]
    require(
        pod.get("kind", "Pod") == "Pod"
        and pod.get("apiVersion", "v1") == "v1"
        and meta["name"] == md["name"]
        and meta["namespace"] == md["namespace"]
        and meta["uid"] == uid
        and md["labels"].items() <= meta["labels"].items()
        and not meta.get("deletionTimestamp")
        and not meta.get("ownerReferences")
        and matches_node(spec["nodeName"], node=node)
        and spec["enableServiceLinks"] is False
        and spec["automountServiceAccountToken"] is False
        and spec.get("serviceAccountName", "default")
        == spec.get("serviceAccount", "default")
        == "default"
        and spec.get("dnsPolicy", "ClusterFirst") == "ClusterFirst"
        and all(spec[k] == v for k, v in original.items() if k != "containers")
        and not any(
            spec.get(k)
            for k in (
                "hostNetwork",
                "hostPID",
                "hostIPC",
                "hostAliases",
                "initContainers",
                "ephemeralContainers",
                "volumes",
                "dnsConfig",
                "resources",
                "shareProcessNamespace",
                "runtimeClassName",
                "overhead",
            )
        )
    )
    ip = _address(status["podIP"])
    require(
        status["phase"] == "Running"
        and status.get("podIPs", [{"ip": ip}]) == [{"ip": ip}]
        and [v["status"] for v in status["conditions"] if v["type"] == "Ready"]
        == ["True"]
    )
    values = status["containerStatuses"]
    by_name = {v["name"]: v for v in values}
    require(len(values) == len(by_name) == len(original["containers"]))
    identities = [
        _container(actual, expected, by_name[expected["name"]])
        for actual, expected in zip(
            spec["containers"], original["containers"], strict=True
        )
    ]
    require(len({x[0] for x in identities}) == len(identities))
    return ip, identities


def verify(ns, desired, pod, visible, uid, *, node=slow_control.NODE):
    """Require the same named, running instances on both reads and one unique lab IP."""
    try:
        require(type(uid) is str and uid and uid.strip() == uid)
        expected = _reference(ns, desired)
        inventory = tuple(visible)
        (member,) = (p for p in inventory if p["metadata"]["uid"] == uid)
        ip, instances = _validate(pod, expected, uid, node=node)
        require(_validate(member, expected, uid, node=node) == (ip, instances))
        for other in inventory:
            if other["metadata"]["uid"] == uid:
                continue
            require(
                other["status"].get("podIP") != ip
                and all(v["ip"] != ip for v in other["status"].get("podIPs", []))
            )
        return ip
    except (AttributeError, IndexError, KeyError, SyntaxError, TypeError, ValueError):
        raise ValueError("unverified crossed RPC Pod") from None
