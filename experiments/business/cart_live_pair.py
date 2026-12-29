"""Render the isolated R147 pair and check supplied Redis endpoint snapshots."""

from copy import deepcopy
from ipaddress import IPv4Address

from experiments.business import incident_copy
from experiments.business.incident_copy import require


def render(ns: str) -> tuple[dict, list[dict]]:
    """Return the namespace, Redis Service, Redis Pod and cart Pod in creation order."""
    namespace, objects, *_ = incident_copy.render(ns)

    def resource(kind, name):
        (obj,) = (
            o for o in objects if o["kind"] == kind and o["metadata"]["name"] == name
        )
        return obj

    def pod(app, name):
        template = resource("Deployment", app)["spec"]["template"]
        obj = {"apiVersion": "v1", "kind": "Pod", **deepcopy(template)}
        obj["metadata"].update(name=name, namespace=ns)
        spec = obj["spec"]
        spec.pop("serviceAccountName", None)
        spec["restartPolicy"] = "Never"
        (server,) = spec["containers"]
        require(
            spec["automountServiceAccountToken"] is False
            and server["imagePullPolicy"] == "Never"
            and all(v.keys() == {"name", "emptyDir"} for v in spec.get("volumes", []))
        )
        return obj

    service = deepcopy(resource("Service", "redis-cart"))
    service["spec"]["selector"]["instance"] = ns
    redis = pod("redis-cart", "redis-live")
    cart = pod("cartservice", "cart-live")
    return namespace, [service, redis, cart]


def _port(port):
    require(
        port["name"] == "tcp-redis"
        and port.get("protocol", "TCP") == "TCP"
        and port["port"] == 6379
        and "nodePort" not in port
    )


def validate_redis(ns: str, service: dict, redis: dict, slices: list[dict]) -> str:
    """Return the Redis Pod IP only for a unique ready, non-terminating backend."""
    try:
        labels = {**incident_copy.labels(ns), "app": "redis-cart"}
        for obj, kind, name in (
            (service, "Service", "redis-cart"),
            (redis, "Pod", "redis-live"),
        ):
            meta = obj["metadata"]
            require(
                obj["kind"] == kind
                and meta["name"] == name
                and meta["namespace"] == ns
                and not meta.get("deletionTimestamp")
                and labels.items() <= meta["labels"].items()
            )

        spec = service["spec"]
        (port,) = spec["ports"]
        _port(port)
        require(
            port["targetPort"] == 6379
            and spec["type"] == "ClusterIP"
            and spec["selector"] == {"app": "redis-cart", "instance": ns}
            and not spec.get("publishNotReadyAddresses")
            and not spec.get("externalIPs")
            and not spec.get("externalName")
        )

        (backend,) = slices
        meta = backend["metadata"]
        (port,) = backend["ports"]
        _port(port)
        require(
            backend["kind"] == "EndpointSlice"
            and backend["addressType"] == "IPv4"
            and meta["namespace"] == ns
            and meta["labels"]["kubernetes.io/service-name"] == "redis-cart"
            and not meta.get("deletionTimestamp")
        )
        if meta.get("ownerReferences"):
            (owner,) = meta["ownerReferences"]
            require(
                owner["kind"] == "Service"
                and owner["name"] == "redis-cart"
                and owner["uid"] == service["metadata"]["uid"]
            )

        (endpoint,) = backend["endpoints"]
        status = endpoint["conditions"]
        ref = endpoint["targetRef"]
        uid = redis["metadata"]["uid"]
        address = redis["status"]["podIP"]
        require(
            isinstance(uid, str)
            and uid
            and ref["kind"] == "Pod"
            and ref["namespace"] == ns
            and ref["name"] == "redis-live"
            and ref["uid"] == uid
            and str(IPv4Address(address)) == address
            and endpoint["addresses"] == [address]
            and status["ready"] is True
            and status["terminating"] is False
            and status.get("serving", True) is True
        )
        return address
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("unverified Redis endpoint") from None
