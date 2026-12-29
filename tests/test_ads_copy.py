"""Offline scope and routing checks for the two-arm ad experiment."""

from copy import deepcopy

import pytest

from experiments.business import ads_copy, incident_copy

NS = "sop-copy-0123456789ab"
SHARED = {
    "cartservice",
    "redis-cart",
    "productcatalogservice",
    "currencyservice",
    "recommendationservice",
}
ALL = SHARED | {"frontend-a", "frontend-b", "adservice-a", "adservice-b"}


def index(items, kind):
    selected = [x for x in items if x["kind"] == kind]
    out = {x["metadata"]["name"]: x for x in selected}
    assert len(out) == len(selected)
    return out


@pytest.fixture(scope="module")
def objects():
    return ads_copy.render(NS)


@pytest.mark.parametrize(
    "ns", ["default", "boutique", "sop-copy-abcdef", NS + "/other"]
)
def test_refuses_unowned_namespaces(ns):
    with pytest.raises(ValueError):
        ads_copy.render(ns)


def test_only_local_services_and_restricted_deployments(objects):
    namespace, items = objects
    assert namespace["metadata"]["name"] == NS
    assert (
        namespace["metadata"]["labels"]["pod-security.kubernetes.io/enforce"]
        == "restricted"
    )
    assert {x["kind"] for x in items} == {"Service", "ServiceAccount", "Deployment"}
    assert all(x["metadata"]["namespace"] == NS for x in items)
    assert all(x["kind"] == "Deployment" for x in items[-len(ALL) :])
    deployments = index(items, "Deployment")
    services = index(items, "Service")
    accounts = index(items, "ServiceAccount")
    assert set(accounts) == (SHARED - {"redis-cart"}) | {"frontend", "adservice"}
    assert set(deployments) == set(services) == ALL
    for name, deployment in deployments.items():
        service = services[name]
        spec = deployment["spec"]
        template = spec["template"]
        pod = template["spec"]
        assert spec.get("replicas", 1) == 1
        assert service["spec"]["type"] == "ClusterIP"
        assert not any(k in service["spec"] for k in ("externalIPs", "externalName"))
        for item in (service, deployment, template):
            assert item["metadata"]["labels"] == {
                **incident_copy.labels(NS),
                "app": name,
            }
        assert (
            service["spec"]["selector"]
            == spec["selector"]["matchLabels"]
            == {"app": name}
        )
        assert not pod.get("initContainers")
        assert not pod.get("hostNetwork")
        assert pod["automountServiceAccountToken"] is False
        if name != "redis-cart":
            assert pod["serviceAccountName"] in accounts
        (container,) = pod["containers"]
        assert container["imagePullPolicy"] == "Never"
        assert not any("hostPort" in p for p in container["ports"])
        assert "livenessProbe" in container and "readinessProbe" in container


def test_unchanged_shared_dependencies_and_paired_resources(objects):
    _, items = objects
    _, base, *_ = incident_copy.render(NS)
    for kind in ("Deployment", "Service"):
        old = index(base, kind)
        new = index(items, kind)
        for name in SHARED:
            assert new[name] == old[name]
        for side in ("a", "b"):
            for original, port in (("frontend", 80), ("adservice", 9555)):
                name = f"{original}-{side}"
                spec = new[name]["spec"]
                if kind == "Service":
                    assert spec["ports"] == old[original]["spec"]["ports"]
                    assert spec["ports"][0]["port"] == port
                else:
                    expected = deepcopy(old[original]["spec"]["template"]["spec"])
                    if original == "frontend":
                        env = expected["containers"][0]["env"]
                        entry = next(e for e in env if e["name"] == "AD_SERVICE_ADDR")
                        entry["value"] = f"adservice-{side}:9555"
                    assert spec["template"]["spec"] == expected


def test_lane_objects_are_independent():
    _, items = ads_copy.render(NS)
    a, b = (
        index(items, "Deployment")[f"frontend-{s}"]["spec"]["template"]["spec"]
        for s in ("a", "b")
    )
    before = deepcopy(b)
    a["containers"][0]["env"].clear()
    assert b == before
