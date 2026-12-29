"""Offline R147 manifests and synthetic EndpointSlice checks."""

from copy import deepcopy

import pytest

from experiments.business import cart_live_pair as pair
from experiments.business import incident_copy

NS = "sop-copy-0123456789ab"
IP = "10.244.0.81"


@pytest.fixture(scope="module")
def rendered():
    return pair.render(NS)


def test_restricted_standalone_pair(rendered):
    namespace, (service, redis, cart) = rendered
    assert namespace["kind"] == "Namespace"
    assert namespace["metadata"] == {
        "name": NS,
        "labels": {
            **incident_copy.labels(NS),
            "pod-security.kubernetes.io/enforce": "restricted",
        },
    }
    assert service["kind"] == "Service"
    assert service["metadata"]["name"] == "redis-cart"
    assert service["spec"]["selector"] == {"app": "redis-cart", "instance": NS}
    for pod, app, name in (
        (redis, "redis-cart", "redis-live"),
        (cart, "cartservice", "cart-live"),
    ):
        assert pod["apiVersion"] == "v1" and pod["kind"] == "Pod"
        assert pod["metadata"] == {
            "name": name,
            "namespace": NS,
            "labels": {**incident_copy.labels(NS), "app": app},
        }
        spec = pod["spec"]
        assert spec["automountServiceAccountToken"] is False
        assert "serviceAccountName" not in spec
        assert spec["restartPolicy"] == "Never"
        assert spec["securityContext"]["runAsNonRoot"] is True
        assert not spec.get("initContainers")
        (server,) = spec["containers"]
        assert server["imagePullPolicy"] == "Never"
        assert server["securityContext"]["allowPrivilegeEscalation"] is False
    assert redis["spec"]["volumes"] == [{"name": "redis-data", "emptyDir": {}}]
    assert not cart["spec"].get("volumes")
    store = redis["spec"]["containers"][0]
    caller = cart["spec"]["containers"][0]
    assert store["image"] == "redis:alpine"
    assert caller["image"].endswith("/cartservice:v0.10.3")
    assert caller["env"] == [{"name": "REDIS_ADDR", "value": "redis-cart:6379"}]
    for probe in ("readinessProbe", "livenessProbe"):
        assert store[probe]["tcpSocket"] == {"port": 6379}
        assert caller[probe]["grpc"] == {"port": 7070}


def test_only_intended_differences_from_verified_source(monkeypatch):
    source = incident_copy.render(NS)
    original = deepcopy(source)
    monkeypatch.setattr(incident_copy, "render", lambda ns: source)
    namespace, (service, redis, cart) = pair.render(NS)
    assert namespace == original[0]
    objects = {(o["kind"], o["metadata"]["name"]): o for o in original[1]}
    expected = deepcopy(objects["Service", "redis-cart"])
    expected["spec"]["selector"]["instance"] = NS
    assert service == expected
    for pod, app in ((redis, "redis-cart"), (cart, "cartservice")):
        spec = deepcopy(objects["Deployment", app]["spec"]["template"]["spec"])
        spec.pop("serviceAccountName", None)
        spec["restartPolicy"] = "Never"
        assert pod["spec"] == spec
    assert source == original


@pytest.mark.parametrize("ns", ["default", "boutique", NS + "-other"])
def test_refuse_non_disposable_namespace(ns):
    with pytest.raises(ValueError):
        pair.render(ns)


@pytest.fixture
def live(rendered):
    service, redis, _ = deepcopy(rendered[1])
    service["metadata"]["uid"] = "service-1"
    service["spec"]["ports"][0]["protocol"] = "TCP"
    redis["metadata"]["uid"] = "pod-1"
    redis["status"] = {"podIP": IP, "phase": "Running"}
    backend = {
        "apiVersion": "discovery.k8s.io/v1",
        "kind": "EndpointSlice",
        "metadata": {
            "namespace": NS,
            "labels": {"kubernetes.io/service-name": "redis-cart"},
            "ownerReferences": [
                {"kind": "Service", "name": "redis-cart", "uid": "service-1"}
            ],
        },
        "addressType": "IPv4",
        "ports": [{"name": "tcp-redis", "protocol": "TCP", "port": 6379}],
        "endpoints": [
            {
                "addresses": [IP],
                "conditions": {"ready": True, "serving": True, "terminating": False},
                "targetRef": {
                    "kind": "Pod",
                    "namespace": NS,
                    "name": "redis-live",
                    "uid": "pod-1",
                },
            }
        ],
    }
    return service, redis, [backend]


def test_accept_exact_ready_redis_without_mutation(live):
    original = deepcopy(live)
    assert pair.validate_redis(NS, *live) == IP
    assert live == original


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("service.metadata.namespace", "other"),
        ("service.metadata.name", "other"),
        ("service.spec.type", "NodePort"),
        ("service.spec.externalIPs", ["192.0.2.1"]),
        ("service.spec.publishNotReadyAddresses", True),
        ("service.spec.selector", {"app": "redis-cart"}),
        ("service.spec.selector.app", "cartservice"),
        ("service.spec.selector.instance", "other"),
        ("service.spec.ports.0.port", 6380),
        ("service.spec.ports.0.protocol", "UDP"),
        ("service.spec.ports.0.targetPort", 6380),
        ("redis.metadata.labels.instance", "other"),
        ("redis.metadata.deletionTimestamp", "2026-01-01T00:00:00Z"),
        ("redis.status.podIP", "10.244.0.82"),
        ("slice.metadata.namespace", "other"),
        ("slice.metadata.labels", {"kubernetes.io/service-name": "other"}),
        ("slice.metadata.ownerReferences.0.uid", "old-service"),
        ("slice.ports.0.name", "other"),
        ("slice.ports.0.port", 6380),
        ("slice.ports.0.protocol", "UDP"),
        ("endpoint.addresses", [IP, "10.244.0.82"]),
        ("endpoint.targetRef.namespace", "other"),
        ("endpoint.targetRef.name", "cart-live"),
        ("endpoint.targetRef.uid", "old-pod"),
        ("endpoint.targetRef.kind", "Service"),
        ("endpoint.conditions.ready", False),
        ("endpoint.conditions.ready", 1),
        ("endpoint.conditions.serving", False),
        ("endpoint.conditions.terminating", True),
        ("endpoint.conditions", {"ready": True}),
    ],
)
def test_refuse_wrong_or_unverified_backend(live, path, value):
    service, redis, (backend,) = live
    obj = {
        "service": service,
        "redis": redis,
        "slice": backend,
        "endpoint": backend["endpoints"][0],
    }
    *prefix, field = path.split(".")
    for part in prefix:
        obj = obj[int(part) if part.isdigit() else part]
    obj[field] = value
    with pytest.raises(ValueError):
        pair.validate_redis(NS, *live)


@pytest.mark.parametrize("which", ["slices", "service_ports", "ports", "endpoints"])
@pytest.mark.parametrize("count", [0, 2])
def test_require_exactly_one_mapping(live, which, count):
    service, _, slices = live
    group = {
        "slices": slices,
        "service_ports": service["spec"]["ports"],
        "ports": slices[0]["ports"],
        "endpoints": slices[0]["endpoints"],
    }[which]
    group *= count
    with pytest.raises(ValueError):
        pair.validate_redis(NS, *live)
