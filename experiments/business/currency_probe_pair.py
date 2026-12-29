"""R173. Render two isolated currency servers and validate supplied Pod responses."""

from copy import deepcopy
from functools import lru_cache
from ipaddress import IPv4Address

from experiments.business import checkout_probe_pair, incident_copy, slow_control
from experiments.business.incident_copy import require

PODS = {"A": "currency-a", "B": "currency-b"}
QUOTAS = {1: {"A": 200, "B": 25}, 2: {"A": 25, "B": 200}}
APP = "currencyservice"
PROBES = ("readinessProbe", "livenessProbe", "startupProbe")


def render(ns: str, batch: int) -> tuple[dict, list[dict]]:
    """Use the same pinned image, port and probes for both quota assignments."""
    require(type(batch) is int and batch in QUOTAS)
    namespace, objects, *_ = incident_copy.render(ns)
    (template,) = (
        o["spec"]["template"]
        for o in objects
        if o["kind"] == "Deployment" and o["metadata"]["name"] == APP
    )
    pods = []
    for side, name in PODS.items():
        pod = {"apiVersion": "v1", "kind": "Pod", **deepcopy(template)}
        pod["metadata"].update(namespace=ns, name=name)
        pod["metadata"]["labels"]["route"] = side
        spec = pod["spec"]
        spec.pop("serviceAccountName", None)
        spec.update(restartPolicy="Never", enableServiceLinks=False)
        (server,) = spec["containers"]
        resources = server["resources"]
        require(
            spec["automountServiceAccountToken"] is False
            and server["imagePullPolicy"] == "Never"
            and server["livenessProbe"]
            == server["readinessProbe"]
            == {"grpc": {"port": 7000}}
            and resources["limits"]["cpu"] == "200m"
            and resources["requests"]["cpu"] == "100m"
        )
        if QUOTAS[batch][side] == 25:
            resources["requests"]["cpu"] = resources["limits"]["cpu"] = "25m"
        # Allow cold Node.js startup at 25m without changing steady-state probes.
        server["startupProbe"] = {
            "grpc": {"port": 7000},
            "periodSeconds": 2,
            "failureThreshold": 75,
        }
        pods.append(pod)
    return namespace, pods


@lru_cache(maxsize=2)
def _expected(ns, batch):
    return {p["metadata"]["name"]: p for p in render(ns, batch)[1]}


def _validate(pod, template):
    meta, spec, status = pod["metadata"], pod["spec"], pod["status"]
    md, original = template["metadata"], template["spec"]
    (current,) = status["containerStatuses"]
    (server,) = spec["containers"]
    (stock,) = original["containers"]
    # PodList entries may omit the two type fields.
    require(
        pod.get("kind", "Pod") == "Pod"
        and pod.get("apiVersion", "v1") == "v1"
        and meta["name"] == md["name"]
        and meta["namespace"] == md["namespace"]
        and md["labels"].items() <= meta["labels"].items()
        and not meta.get("deletionTimestamp")
        and not meta.get("ownerReferences")
        and spec["nodeName"] == slow_control.NODE
        and spec["restartPolicy"] == "Never"
        and spec["automountServiceAccountToken"] is False
        and spec["enableServiceLinks"] is False
        and spec.get("serviceAccountName", "default") == "default"
        and spec.get("dnsPolicy", "ClusterFirst") == "ClusterFirst"
        and spec["securityContext"] == original["securityContext"]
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
            )
        )
    )
    require(
        status["phase"] == "Running"
        and status.get("podIPs", [{"ip": status["podIP"]}]) == [{"ip": status["podIP"]}]
        and [v["status"] for v in status["conditions"] if v["type"] == "Ready"]
        == ["True"]
        and current["name"] == server["name"] == stock["name"]
        and current["ready"] is True
        and current.get("started", True) is True
        and type(current["restartCount"]) is int
        and current["restartCount"] == 0
        and current.get("resources", stock["resources"]) == stock["resources"]
        and current.get("allocatedResources", stock["resources"]["requests"])
        == stock["resources"]["requests"]
    )
    (port,) = server["ports"]
    require(
        all(
            server[k] == stock[k]
            for k in ("image", "imagePullPolicy", "resources", "securityContext", "env")
        )
        and not any(
            server.get(k)
            for k in (
                "envFrom",
                "command",
                "args",
                "lifecycle",
                "volumeMounts",
                "volumeDevices",
                "workingDir",
            )
        )
        and stock["ports"][0].items() <= port.items()
        and port.get("protocol", "TCP") == "TCP"
        and not port.get("hostPort")
        and not port.get("hostIP")
    )
    for key in PROBES:
        probe = server[key]
        require(not (probe.keys() & {"exec", "tcpSocket", "httpGet"}))
        checkout_probe_pair._probe(probe, stock[key])
    return current.get("containerID"), current.get("imageID")


def verify(ns, batch, side, pod, all_pods, uid) -> str:
    """Bind the supplied replica to one current UID and one private lab address."""
    try:
        require(type(batch) is int and batch in QUOTAS and side in PODS)
        require(type(uid) is str and uid.strip() == uid and uid)
        inventory = tuple(all_pods)
        address = slow_control._destination(ns, pod, inventory, uid, APP)
        require(type(address) is str and 2 <= IPv4Address(address).packed[-1] <= 254)
        (member,) = (p for p in inventory if p["metadata"]["uid"] == uid)
        require(
            all(
                ip["ip"] != address
                for p in inventory
                if p["metadata"]["uid"] != uid
                for ip in p["status"].get("podIPs", [])
            )
        )
        template = _expected(ns, batch)[PODS[side]]
        require(_validate(pod, template) == _validate(member, template))
        return address
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("unverified currency replica") from None
