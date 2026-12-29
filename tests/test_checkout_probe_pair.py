"""R149 manifests and synthetic Kubernetes API responses only."""

from copy import deepcopy

import pytest

from experiments.business import checkout_probe_pair as pair
from experiments.business import incident_copy, slow_control
from scripts import checkout_receiver_probe as receiver

NS = "sop-copy-0123456789ab"
IPS = {s: f"10.244.0.{i}" for i, s in enumerate("ABTRPXQELM", 40)}


@pytest.fixture(scope="module")
def rendered():
    return pair.render(NS)


def test_creation_order_and_isolation(rendered):
    namespace, items = rendered
    assert namespace["metadata"] == {
        "name": NS,
        "labels": {
            **incident_copy.labels(NS),
            "pod-security.kubernetes.io/enforce": "restricted",
        },
    }
    services, pods = items[:8], items[8:]
    assert {s["metadata"]["name"] for s in services} == {
        "productcatalogservice",
        "catalog-b",
        "redis-cart",
        "cartservice",
        "paymentservice",
        "currencyservice",
        "shippingservice",
        "emailservice",
    }
    assert [p["metadata"]["name"] for p in pods] == [
        "redis-live",
        "catalog-a",
        "catalog-b",
        "payment-live",
        "currency-live",
        "shipping-live",
        "email-live",
        "cart-live",
        "checkout-a",
        "checkout-b",
    ]
    for pod in pods:
        meta, spec = pod["metadata"], pod["spec"]
        side = meta["labels"]["route"]
        assert pod["kind"] == "Pod" and meta["namespace"] == NS
        assert meta["name"] == pair.PODS[side]
        assert meta["labels"]["app"] == pair.APPS[side]
        assert spec["automountServiceAccountToken"] is False
        assert spec["restartPolicy"] == "Never"
        assert spec["enableServiceLinks"] is False
        assert "serviceAccountName" not in spec
        assert not spec.get("initContainers")
        assert spec["securityContext"]["runAsNonRoot"] is True
        (server,) = spec["containers"]
        assert server["imagePullPolicy"] == "Never"
        assert server["securityContext"]["privileged"] is False
        assert server["securityContext"]["allowPrivilegeEscalation"] is False
        assert server["securityContext"]["capabilities"]["drop"] == ["ALL"]
    for svc in services:
        spec = svc["spec"]
        assert svc["kind"] == "Service" and spec["type"] == "ClusterIP"
        selector = spec["selector"]
        assert selector["instance"] == NS
        assert [
            p["metadata"]["name"]
            for p in pods
            if selector.items() <= p["metadata"]["labels"].items()
        ] == [pair.PODS[selector["route"]]]


def test_only_b_waits_and_only_m_uses_b(rendered):
    _, items = rendered
    source = {
        o["metadata"]["name"]: o["spec"]["template"]["spec"]["containers"][0]
        for o in incident_copy.render(NS)[1]
        if o["kind"] == "Deployment"
    }
    for pod in items[8:]:
        tag = pod["metadata"]["labels"]["route"]
        baseline = deepcopy(source[pair.APPS[tag]])
        if tag == "B":
            baseline["env"].append({"name": "EXTRA_LATENCY", "value": "185ms"})
        if tag == "M":
            next(
                v
                for v in baseline["env"]
                if v["name"] == "PRODUCT_CATALOG_SERVICE_ADDR"
            )["value"] = "catalog-b:3550"
        assert pod["spec"]["containers"] == [baseline]


@pytest.mark.parametrize("ns", ["default", "boutique", NS + "x"])
def test_only_disposable_namespaces(ns):
    with pytest.raises(ValueError):
        pair.render(ns)


@pytest.fixture
def live(rendered):
    items = deepcopy(rendered[1])
    services, pods = items[:8], items[8:]
    for pod in pods:
        side = pod["metadata"]["labels"]["route"]
        pod["metadata"]["uid"] = "pod-" + side
        spec = pod["spec"]
        spec.update(
            nodeName=slow_control.NODE,
            serviceAccountName="default",
            dnsPolicy="ClusterFirst",
        )
        (server,) = spec["containers"]
        for key in ("readinessProbe", "livenessProbe"):
            if "grpc" in server[key]:
                server[key]["grpc"]["service"] = ""
            server[key].setdefault("periodSeconds", 10)
            server[key].update(timeoutSeconds=1, failureThreshold=3, successThreshold=1)
        pod["status"] = {
            "podIP": IPS[side],
            "podIPs": [{"ip": IPS[side]}],
            "conditions": [{"type": "Ready", "status": "True"}],
            "phase": "Running",
            "containerStatuses": [
                {"name": server["name"], "ready": True, "restartCount": 0}
            ],
        }
    slices = []
    for i, svc in enumerate(services, 20):
        meta, spec = svc["metadata"], svc["spec"]
        side = spec["selector"]["route"]
        meta["uid"] = "svc-" + side
        spec["clusterIP"] = f"10.96.0.{i}"
        spec["clusterIPs"] = [spec["clusterIP"]]
        (port,) = spec["ports"]
        port["protocol"] = "TCP"
        slices.append(
            {
                "kind": "EndpointSlice",
                "addressType": "IPv4",
                "metadata": {
                    "namespace": NS,
                    "labels": {"kubernetes.io/service-name": meta["name"]},
                    "ownerReferences": [
                        {"kind": "Service", "name": meta["name"], "uid": meta["uid"]}
                    ],
                },
                "ports": [
                    {
                        "name": port["name"],
                        "protocol": "TCP",
                        "port": port["targetPort"],
                    }
                ],
                "endpoints": [
                    {
                        "nodeName": slow_control.NODE,
                        "conditions": {
                            "ready": True,
                            "serving": True,
                            "terminating": False,
                        },
                        "addresses": [IPS[side]],
                        "targetRef": {
                            "kind": "Pod",
                            "name": pair.PODS[side],
                            "namespace": NS,
                            "uid": "pod-" + side,
                        },
                    }
                ],
            }
        )
    return pods, services, slices


def test_exact_backend_per_service_and_direct_checkout_ips(live):
    pods, services, slices = live
    original = deepcopy(live)
    assert pair.validate(NS, pods[::-1], services, slices[::-1]) == IPS
    assert live == original
    assert services[-1]["spec"]["ports"][0]["port"] == 5000
    assert slices[-1]["ports"][0]["port"] == 8080


@pytest.mark.parametrize("index", [0, 1, 2])
@pytest.mark.parametrize("change", ["remove", "add", "duplicate"])
def test_missing_duplicate_or_additional_resources(live, index, change):
    group = live[index]
    if change == "remove":
        group.pop()
    elif change == "add":
        group.append(group[0])
    else:
        group[-1] = group[0]
    with pytest.raises(ValueError):
        pair.validate(NS, *live)


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("pod.metadata.namespace", "boutique"),
        ("pod.metadata.labels.route", "B"),
        ("pod.metadata.labels.instance", NS + "x"),
        ("pod.metadata.deletionTimestamp", "2027-01-01T00:00:00Z"),
        ("pod.spec.nodeName", "other"),
        ("pod.spec.hostNetwork", True),
        ("pod.spec.automountServiceAccountToken", True),
        ("pod.spec.volumes", [{"name": "extra", "projected": {}}]),
        ("pod.spec.dnsPolicy", "Default"),
        ("pod.spec.hostAliases", [{"ip": "127.0.0.1"}]),
        ("pod.spec.securityContext.runAsNonRoot", False),
        ("pod.spec.initContainers", [{"name": "extra"}]),
        ("pod.status.conditions.0.status", "False"),
        ("pod.status.containerStatuses.0.ready", 1),
        ("pod.status.containerStatuses.0.restartCount", 1),
        ("pod.status.containerStatuses.0.name", "other"),
        ("pod.status.podIPs", [{"ip": IPS["A"]}, {"ip": IPS["B"]}]),
        ("server.image", "other"),
        ("server.imagePullPolicy", "Always"),
        ("server.securityContext.privileged", True),
        ("server.envFrom", [{"secretRef": {"name": "unknown"}}]),
        ("server.ports.0.containerPort", 80),
        ("server.livenessProbe.grpc.port", 8000),
        ("server.livenessProbe.periodSeconds", 20),
        ("stock.env.1.value", "catalog-b:3550"),
        ("alternate.env.1.value", "productcatalogservice:3550"),
        ("alternate.env.3.value", "emailservice:5000"),
        ("cart.env.0.value", "redis-cart.boutique:6379"),
        ("delayed.env.2.value", "205ms"),
        ("service.spec.selector.route", "B"),
        ("service.spec.selector", {"app": "productcatalogservice"}),
        ("service.spec.type", "NodePort"),
        ("service.spec.externalIPs", ["192.0.2.1"]),
        ("service.spec.publishNotReadyAddresses", True),
        ("service.spec.ports.0.targetPort", 80),
        ("service.spec.ports.0.protocol", "UDP"),
        ("service.spec.ports.0.port", 80),
        ("slice.metadata.ownerReferences.0.uid", "old"),
        ("slice.metadata.namespace", "other"),
        ("slice.ports.0.port", 80),
        ("slice.ports.0.protocol", "UDP"),
        ("slice.endpoints.0.targetRef.kind", "Service"),
        ("slice.endpoints.0.targetRef.name", "catalog-b"),
        ("slice.endpoints.0.targetRef.uid", "stale"),
        ("slice.endpoints.0.targetRef.namespace", "other"),
        ("slice.endpoints.0.conditions.ready", False),
        ("slice.endpoints.0.conditions.terminating", True),
        ("slice.endpoints.0.conditions.serving", False),
        ("slice.endpoints.0.addresses", [IPS["B"]]),
        ("slice.endpoints", []),
    ],
)
def test_untrusted_target_rejected(live, path, value):
    pods, services, slices = live
    servers = {
        p["metadata"]["labels"]["route"]: p["spec"]["containers"][0] for p in pods
    }
    obj = {
        "pod": pods[1],
        "server": servers["A"],
        "stock": servers["L"],
        "alternate": servers["M"],
        "cart": servers["T"],
        "delayed": servers["B"],
        "service": services[0],
        "slice": slices[0],
    }
    *parts, field = path.split(".")
    for part in parts:
        obj = obj[int(part) if part.isdigit() else part]
    obj[field] = value
    with pytest.raises(ValueError):
        pair.validate(NS, *live)


@pytest.mark.parametrize("side", list("ATLM"))
def test_receiver_destinations_keep_identity_and_address_guards(live, side):
    pods = live[0]
    pod = next(p for p in pods if p["metadata"]["name"] == pair.PODS[side])
    uid = pod["metadata"]["uid"]
    assert receiver.destination(NS, pod, iter(pods), uid, side) == IPS[side]
    with pytest.raises(ValueError):
        receiver.destination(NS, pod, pods, "replaced", side)
    shadow = {"metadata": {"uid": "different"}, "status": {"podIP": IPS[side]}}
    with pytest.raises(ValueError):
        receiver.destination(NS, pod, [*pods, shadow], uid, side)
    with pytest.raises(ValueError):
        receiver.destination(NS, pod, pods, uid, "L" if side != "L" else "M")


@pytest.mark.parametrize("side", list("ATPXQ"))
def test_only_verified_destinations(live, side):
    pods = live[0]
    pod = next(p for p in pods if p["metadata"]["name"] == pair.PODS[side])
    uid = pod["metadata"]["uid"]
    assert pair.destination(NS, pod, iter(pods), uid, side) == IPS[side]
    for stale in (
        {"metadata": {"uid": uid}, "status": {"podIP": "10.244.0.123"}},
        {"metadata": {"uid": "alien"}, "status": {"podIP": IPS[side]}},
        {"metadata": {"uid": "alien"}, "status": {"podIPs": [{"ip": IPS[side]}]}},
    ):
        with pytest.raises(ValueError):
            pair.destination(NS, pod, [*pods, stale], uid, side)
    with pytest.raises(ValueError):
        pair.destination(NS, pod, pods, "old", side)


@pytest.mark.parametrize("side", ["D", "B", "L", "M", "R", "E", "AT", "", None])
def test_forbidden_destination_even_with_correct_identity(live, side):
    pods = live[0]
    name = pair.PODS.get(side, "catalog-a")
    pod = next(p for p in pods if p["metadata"]["name"] == name)
    with pytest.raises(ValueError):
        pair.destination(NS, pod, pods, pod["metadata"]["uid"], side)


def test_wrong_catalog_even_with_the_same_app_and_port(live):
    pods = live[0]
    with pytest.raises(ValueError):
        pair.destination(NS, pods[2], pods, "pod-B", "A")
