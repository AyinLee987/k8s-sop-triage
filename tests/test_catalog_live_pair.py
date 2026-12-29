"""Offline checks for the catalog probe manifests."""

from copy import deepcopy

import pytest

from experiments.business import catalog_live_pair, incident_copy

NS = "sop-copy-0567deda1234"


def test_renders_only_the_restricted_namespace_and_two_standalone_pods():
    namespace, pods = catalog_live_pair.render(NS)
    assert namespace["kind"] == "Namespace"
    assert namespace["metadata"] == {
        "name": NS,
        "labels": {
            **incident_copy.labels(NS),
            "pod-security.kubernetes.io/enforce": "restricted",
        },
    }
    for pod, name in zip(pods, ["catalog-a", "catalog-b"], strict=True):
        assert pod["apiVersion"] == "v1"
        assert pod["kind"] == "Pod"
        assert pod["metadata"] == {
            "name": name,
            "namespace": NS,
            "labels": {**incident_copy.labels(NS), "app": "productcatalogservice"},
        }
        spec = pod["spec"]
        assert spec["restartPolicy"] == "Never"
        assert spec["automountServiceAccountToken"] is False
        assert "serviceAccountName" not in spec
        assert spec["securityContext"]["runAsNonRoot"] is True
        (server,) = spec["containers"]
        assert server["name"] == "server"
        assert server["image"] == (
            "us-central1-docker.pkg.dev/google-samples/microservices-demo/"
            "productcatalogservice:v0.10.3"
        )
        assert server["imagePullPolicy"] == "Never"
        assert server["securityContext"]["allowPrivilegeEscalation"] is False
        assert server["ports"] == [{"containerPort": 3550}]
        assert (
            server["livenessProbe"]
            == server["readinessProbe"]
            == {"grpc": {"port": 3550}}
        )


def test_only_b_adds_business_latency_and_both_preserve_the_template(monkeypatch):
    source = incident_copy.render(NS)
    template = next(
        obj["spec"]["template"]
        for obj in source[1]
        if obj["kind"] == "Deployment"
        and obj["metadata"]["name"] == "productcatalogservice"
    )
    original = deepcopy(template)
    monkeypatch.setattr(incident_copy, "render", lambda ns: source)
    namespace, (stock, delayed) = catalog_live_pair.render(NS)
    assert namespace == source[0]
    expected = deepcopy(original["spec"])
    del expected["serviceAccountName"]
    expected["restartPolicy"] = "Never"
    assert stock["spec"] == expected
    env = expected["containers"][0]["env"]
    assert all(v["name"] != "EXTRA_LATENCY" for v in env)
    env.append({"name": "EXTRA_LATENCY", "value": "205ms"})
    assert delayed["spec"] == expected

    delayed["spec"]["containers"][0]["livenessProbe"]["grpc"]["port"] = 9999
    delayed["metadata"]["labels"].clear()
    assert stock["spec"]["containers"][0]["livenessProbe"]["grpc"]["port"] == 3550
    assert stock["metadata"]["labels"] == original["metadata"]["labels"]
    assert template == original


@pytest.mark.parametrize("ns", ["default", "boutique", NS + "-other"])
def test_rejects_namespaces_outside_the_disposable_copy(ns):
    with pytest.raises(ValueError):
        catalog_live_pair.render(ns)
