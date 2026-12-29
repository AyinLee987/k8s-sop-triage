"""R149 checkout replicas and offline checks of the supplied Kubernetes objects."""

from copy import deepcopy
from functools import lru_cache
from ipaddress import IPv4Address

from experiments.business import incident_copy, slow_control
from experiments.business.incident_copy import require

PODS = {
    "A": "catalog-a",
    "B": "catalog-b",
    "T": "cart-live",
    "R": "redis-live",
    "P": "payment-live",
    "X": "currency-live",
    "Q": "shipping-live",
    "E": "email-live",
    "L": "checkout-a",
    "M": "checkout-b",
}
APPS = {
    "A": "productcatalogservice",
    "B": "productcatalogservice",
    "T": "cartservice",
    "R": "redis-cart",
    "P": "paymentservice",
    "X": "currencyservice",
    "Q": "shippingservice",
    "E": "emailservice",
    "L": "checkoutservice",
    "M": "checkoutservice",
}
SERVICES = {s: "catalog-b" if s == "B" else APPS[s] for s in "ABTRPXQE"}
SERVICE_LABEL = "kubernetes.io/service-name"


def render(ns: str) -> tuple[dict, list[dict]]:
    """Create Services first, then Redis, downstreams, Cart and the two callers."""
    namespace, objects, *_ = incident_copy.render(ns)
    source = {
        (o["kind"], o["metadata"]["name"]): o["spec"]
        for o in objects
        if o["kind"] in {"Deployment", "Service"}
    }
    items = []
    for side, name in SERVICES.items():
        app = APPS[side]
        spec = deepcopy(source["Service", app])
        require(spec["type"] == "ClusterIP" and spec["selector"] == {"app": app})
        spec["selector"].update(instance=ns, route=side)
        labels = {**incident_copy.labels(ns), "app": app, "route": side}
        items.append(
            {
                "kind": "Service",
                "apiVersion": "v1",
                "metadata": {"name": name, "namespace": ns, "labels": labels},
                "spec": spec,
            }
        )

    for side in "RABPXQETLM":
        template = source["Deployment", APPS[side]]["template"]
        pod = {"kind": "Pod", "apiVersion": "v1", **deepcopy(template)}
        pod["metadata"].update(namespace=ns, name=PODS[side])
        pod["metadata"]["labels"]["route"] = side
        spec = pod["spec"]
        spec.pop("serviceAccountName", None)
        spec.update(restartPolicy="Never", enableServiceLinks=False)
        (server,) = spec["containers"]
        require(
            spec["automountServiceAccountToken"] is False
            and not spec.get("initContainers")
            and server["imagePullPolicy"] == "Never"
            and all(v.keys() == {"name", "emptyDir"} for v in spec.get("volumes", []))
        )
        if side == "B":
            require(all(v["name"] != "EXTRA_LATENCY" for v in server["env"]))
            server["env"].append({"name": "EXTRA_LATENCY", "value": "185ms"})
        if side in "LM":
            (addr,) = (
                e for e in server["env"] if e["name"] == "PRODUCT_CATALOG_SERVICE_ADDR"
            )
            require(addr["value"] == "productcatalogservice:3550")
            if side == "M":
                addr["value"] = "catalog-b:3550"
        items.append(pod)
    return namespace, items


@lru_cache(maxsize=1)
def _expected(ns):
    # Private, independent templates for repeated checks of the same replica.
    _, items = render(ns)
    return {(o["kind"], o["metadata"]["name"]): o for o in items}


def _metadata(ns, obj, kind, name):
    expected = _expected(ns)[kind, name]
    meta = obj["metadata"]
    require(
        obj["kind"] == kind
        and meta["name"] == name
        and meta["namespace"] == ns
        and isinstance(meta["uid"], str)
        and meta["uid"].strip()
        and not meta.get("deletionTimestamp")
        and expected["metadata"]["labels"].items() <= meta["labels"].items()
    )
    return expected["spec"]


def _probe(actual, original):
    protocol = "tcpSocket" if "tcpSocket" in original else "grpc"
    require(
        actual[protocol]["port"] == original[protocol]["port"]
        and not actual[protocol].get("service")
        and not actual[protocol].get("host")
    )
    defaults = {
        "periodSeconds": 10,
        "initialDelaySeconds": 0,
        "timeoutSeconds": 1,
        "failureThreshold": 3,
        "successThreshold": 1,
    }
    require(all(actual.get(k, v) == original.get(k, v) for k, v in defaults.items()))


def _verify_pod(ns, pod, inventory, uid, side):
    expected = _metadata(ns, pod, "Pod", PODS[side])
    address = slow_control._destination(ns, pod, inventory, uid, APPS[side])
    spec, status = pod["spec"], pod["status"]
    (server,) = spec["containers"]
    (original,) = expected["containers"]
    (current,) = status["containerStatuses"]
    require(
        isinstance(address, str)
        and uid == uid.strip()
        and sum(p["metadata"]["uid"] == uid for p in inventory) == 1
        and status.get("podIPs", [{"ip": address}]) == [{"ip": address}]
        and all(
            ip["ip"] != address
            for p in inventory
            if p["metadata"]["uid"] != uid
            for ip in p["status"].get("podIPs", [])
        )
        and current["name"] == server["name"] == original["name"]
        and current["ready"] is True
        and type(current["restartCount"]) is int
        and current["restartCount"] == 0
        and [c["status"] for c in status["conditions"] if c["type"] == "Ready"]
        == ["True"]
    )
    require(
        spec["restartPolicy"] == "Never"
        and spec["automountServiceAccountToken"] is False
        and spec["enableServiceLinks"] is False
        and not any(
            spec.get(k)
            for k in (
                "hostNetwork",
                "hostPID",
                "hostIPC",
                "hostAliases",
                "initContainers",
                "ephemeralContainers",
                "dnsConfig",
            )
        )
        and spec.get("dnsPolicy", "ClusterFirst") == "ClusterFirst"
        and spec.get("volumes", []) == expected.get("volumes", [])
        and server.get("volumeMounts", []) == original.get("volumeMounts", [])
        and server["image"] == original["image"]
        and server["imagePullPolicy"] == "Never"
        and server.get("env", []) == original.get("env", [])
        and not any(server.get(k) for k in ("envFrom", "command", "args", "lifecycle"))
        and expected["securityContext"].items() <= spec["securityContext"].items()
        and original["securityContext"].items() <= server["securityContext"].items()
    )
    (port,) = server["ports"]
    require(
        port["containerPort"] == original["ports"][0]["containerPort"]
        and port.get("protocol", "TCP") == "TCP"
        and not port.get("hostPort")
    )
    for key in ("readinessProbe", "livenessProbe"):
        _probe(server[key], original[key])
    return address


def destination(ns, pod, all_pods, uid, side):
    """Check an injection destination against the complete node-wide inventory."""
    try:
        require(isinstance(side, str) and side in {"A", "T", "P", "X", "Q"})
        return _verify_pod(ns, pod, tuple(all_pods), uid, side)
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("unverified checkout destination") from None


def _verify_service(ns, side, service, backend, pod, address):
    name = SERVICES[side]
    expected = _metadata(ns, service, "Service", name)
    spec = service["spec"]
    (port,) = spec["ports"]
    (original,) = expected["ports"]
    cluster = spec["clusterIP"]
    require(
        spec["type"] == "ClusterIP"
        and str(IPv4Address(cluster)) == cluster
        and spec.get("clusterIPs", [cluster]) == [cluster]
        and spec["selector"] == expected["selector"]
        and not any(
            spec.get(k)
            for k in ("externalIPs", "externalName", "publishNotReadyAddresses")
        )
        and original.items() <= port.items()
        and port.get("protocol", "TCP") == "TCP"
        and "nodePort" not in port
    )
    meta = backend["metadata"]
    (owner,) = meta["ownerReferences"]
    (target,) = backend["ports"]
    require(
        backend["kind"] == "EndpointSlice"
        and backend["addressType"] == "IPv4"
        and meta["namespace"] == ns
        and meta["labels"][SERVICE_LABEL] == name
        and not meta.get("deletionTimestamp")
        and owner["kind"] == "Service"
        and owner["name"] == name
        and owner["uid"] == service["metadata"]["uid"]
        and target["port"] == original["targetPort"]
        and target["name"] == original["name"]
        and target.get("protocol", "TCP") == "TCP"
    )
    (endpoint,) = backend["endpoints"]
    ref = endpoint["targetRef"]
    conditions = endpoint["conditions"]
    require(
        endpoint["addresses"] == [address]
        and endpoint.get("nodeName", slow_control.NODE) == slow_control.NODE
        and ref["kind"] == "Pod"
        and ref["namespace"] == ns
        and ref["name"] == PODS[side]
        and ref["uid"] == pod["metadata"]["uid"]
        and conditions["ready"] is True
        and conditions["terminating"] is False
        and conditions.get("serving", True) is True
    )
    return cluster


def validate(
    ns: str, pods: list[dict], services: list[dict], slices: list[dict]
) -> dict[str, str]:
    """Check both direct callers and exactly one ready backend for each Service."""
    try:
        require(
            len(pods) == len(PODS) and len(services) == len(slices) == len(SERVICES)
        )
        by_name = {p["metadata"]["name"]: p for p in pods}
        routes = {s["metadata"]["name"]: s for s in services}
        endpoints = {s["metadata"]["labels"][SERVICE_LABEL]: s for s in slices}
        require(len({s["metadata"]["uid"] for s in services}) == len(SERVICES))
        addresses = {}
        for side, name in PODS.items():
            pod = by_name[name]
            addresses[side] = _verify_pod(ns, pod, pods, pod["metadata"]["uid"], side)
        clusters = {
            _verify_service(
                ns,
                side,
                routes[name],
                endpoints[name],
                by_name[PODS[side]],
                addresses[side],
            )
            for side, name in SERVICES.items()
        }
        require(
            len(clusters) == len(SERVICES) and clusters.isdisjoint(addresses.values())
        )
        return addresses
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("unverified checkout replica") from None
