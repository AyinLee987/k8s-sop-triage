"""Offline checks for the disposable FL05 copy. Never invoke kubectl."""

import json

import pytest

from experiments.business import incident_copy as lab

NS = "sop-copy-0567deda1234"
SECOND = "sop-copy-fff000ab0180"
REGISTRY = "us-central1-docker.pkg.dev/google-samples/microservices-demo/"
CORE = {
    "adservice",
    "cartservice",
    "checkoutservice",
    "currencyservice",
    "emailservice",
    "frontend",
    "paymentservice",
    "productcatalogservice",
    "recommendationservice",
    "shippingservice",
    "loadgenerator",
}
BACKGROUND = {"catalog-crawler", "promo-feed-sync", "uptime-checker"}
PAY = "PAYMENT_SERVICE_ADDR"
CAT = "PRODUCT_CATALOG_SERVICE_ADDR"


def pod(obj):
    return obj["spec"]["template"]["spec"]


def env(container):
    items = container["env"]
    out = {x["name"]: x["value"] for x in items}
    assert len(out) == len(items)
    return out


def index(objects, kind):
    selected = [o for o in objects if o["kind"] == kind]
    keyed = {o["metadata"]["name"]: o for o in selected}
    assert len(keyed) == len(selected)
    return keyed


@pytest.fixture(scope="module")
def rendered():
    return lab.render(NS)


@pytest.mark.parametrize(
    "name",
    [
        "",
        "default",
        "boutique",
        "kube-system",
        "sop-copy",
        "sop-copy-00000000000",
        "sop-copy-0000000000000",
        "sop-copy-FFFFFFFFFFFF",
        NS + "\n",
        NS + "/other",
        NS + "-backup",
    ],
)
def test_refuse_preserved_and_noncanonical_namespaces(name):
    with pytest.raises(ValueError):
        lab.render(name)


def test_ownership_scope_and_startup_order(rendered):
    ns, objs, _, _, _ = rendered
    labels = {"study": "sop-copy", "instance": NS}
    assert ns["kind"] == "Namespace" and ns["metadata"]["name"] == NS
    assert ns["metadata"]["labels"] == {
        **labels,
        "pod-security.kubernetes.io/enforce": "restricted",
    }
    for obj in objs:
        assert obj["kind"] in {"Deployment", "Service", "ServiceAccount", "Secret"}
        assert obj["metadata"]["namespace"] == NS
        assert labels.items() <= obj["metadata"]["labels"].items()
        if obj["kind"] == "Deployment":
            assert (
                labels.items() <= obj["spec"]["template"]["metadata"]["labels"].items()
            )
    assert set(index(objs, "Deployment")) == CORE | BACKGROUND | {"redis-cart"}
    assert set(index(objs, "Secret")) == {"ops-jobs"}
    assert set(index(objs, "ServiceAccount")) == CORE
    assert all(o["kind"] != "Deployment" for o in objs[:-15])
    assert all(o["kind"] == "Deployment" for o in objs[-15:])
    assert objs[-1]["metadata"]["name"] == "loadgenerator"


def test_no_external_services_and_all_addresses_local(rendered):
    _, objs, changes, repair, _ = rendered
    services = index(objs, "Service")
    assert set(services) == (CORE - {"loadgenerator"}) | {"redis-cart"}
    targets = set()
    for name, s in services.items():
        spec = s["spec"]
        assert spec.get("type", "ClusterIP") == "ClusterIP"
        assert not ({"externalIPs", "externalName", "loadBalancerIP"} & spec.keys())
        assert spec["selector"]["app"] == name
        for port in spec["ports"]:
            assert "nodePort" not in port
            targets.add(f"{name}:{port['port']}")
    assert {
        "paymentservice:50051",
        "emailservice:5000",
        "productcatalogservice:3550",
    } <= targets
    for name, d in index(objs, "Deployment").items():
        spec = pod(d)
        for c in spec.get("initContainers", []) + spec["containers"]:
            for variable in c.get("env", []):
                if variable["name"].endswith("_ADDR"):
                    # The stock frontend also names the optional, undeployed assistant.
                    if (
                        name == "frontend"
                        and variable["name"] == "SHOPPING_ASSISTANT_SERVICE_ADDR"
                    ):
                        assert variable["value"] == "shoppingassistantservice:80"
                    else:
                        assert variable["value"] in targets
    assert ".boutique." not in json.dumps([objs, changes, repair])
    address = env(pod(changes["checkoutservice"])["containers"][0])[CAT]
    assert address == f"productcatalogservice.{NS}.svc.cluster.local:3550"


def test_cached_images_restricted_pods_and_no_credentials(rendered):
    _, objs, changes, _, _ = rendered
    for name, d in index(objs, "Deployment").items():
        spec = pod(d)
        assert spec["automountServiceAccountToken"] is False
        assert not any(
            spec.get(field) for field in ("hostPID", "hostIPC", "hostNetwork")
        )
        assert spec["securityContext"]["runAsNonRoot"] is True
        assert spec["securityContext"]["seccompProfile"] == {"type": "RuntimeDefault"}
        assert not any("hostPath" in volume for volume in spec.get("volumes", []))
        if name == "redis-cart":
            expected = "redis:alpine"
        else:
            service = "loadgenerator" if name in BACKGROUND else name
            expected = f"{REGISTRY}{service}:v0.10.3"
        assert [c["image"] for c in spec["containers"]] == [expected]
        init = spec.get("initContainers", [])
        assert [c["image"] for c in init] == (
            ["busybox:latest"] if name == "loadgenerator" else []
        )
        for container in spec["containers"] + init:
            assert container["imagePullPolicy"] == "Never"
            ctx = container["securityContext"]
            assert ctx["allowPrivilegeEscalation"] is False and ctx["capabilities"] == {
                "drop": ["ALL"]
            }
            assert not ctx.get("privileged")
            assert all("hostPort" not in x for x in container.get("ports", []))
    whole = json.dumps([objs, changes])
    assert "serviceAccountToken" not in whole
    assert "/var/run/secrets/kubernetes.io" not in whole


def test_release_noise_follows_original_and_only_target_changes_during_repair(rendered):
    _, objs, changes, repair, symptom = rendered
    original, steps = lab.lesson()
    assert symptom == original and symptom
    assert list(changes) == ["checkoutservice", "currencyservice"]
    baseline = env(pod(index(objs, "Deployment")["checkoutservice"])["containers"][0])
    assert (
        baseline[PAY] == "paymentservice:50051"
        and baseline[CAT] == "productcatalogservice:3550"
    )
    [server] = pod(changes["checkoutservice"])["containers"]
    changed = env(server)
    assert changed == {
        PAY: "emailservice:5000",
        CAT: f"productcatalogservice.{NS}.svc.cluster.local:3550",
        "RELEASE_TAG": "2026.11.25-5",
    }
    template = json.loads(steps[0]["kubectl"][-1])
    old = pod(template)["containers"][0]["env"]
    field = next(x for x in old if x["name"] == CAT)
    assert field["value"] == "productcatalogservice.boutique.svc.cluster.local:3550"
    field["value"] = changed[CAT]
    assert changes["checkoutservice"] == template
    noisy = json.loads(steps[2]["kubectl"][-1])
    main, side = pod(noisy)["containers"]
    assert (
        side["name"] == "log-shipper"
        and side["image"] == REGISTRY + "loadgenerator:v0.10.3"
    )
    assert env(main)["RELEASE_TAG"] == changed["RELEASE_TAG"]
    side["imagePullPolicy"] = "Never"
    assert changes["currencyservice"] == noisy
    assert repair == {
        "spec": {
            "template": {
                "spec": {
                    "containers": [
                        {
                            "name": "server",
                            "env": [{"name": PAY, "value": baseline[PAY]}],
                        }
                    ]
                }
            }
        }
    }
    merged = changed | env(pod(repair)["containers"][0])
    assert merged == changed | {PAY: "paymentservice:50051"}


def test_two_renders_do_not_share_namespace_or_patch_state(rendered):
    other = lab.render(SECOND)
    assert NS not in json.dumps(other)
    assert SECOND not in json.dumps(rendered)
    assert json.dumps(other).replace(SECOND, NS) == json.dumps(rendered)
    pod(other[2]["checkoutservice"])["containers"][0]["env"].clear()
    assert lab.render(NS) == rendered


@pytest.mark.parametrize("file", list(lab.BASE))
def test_refuse_different_manifest_hash(file, monkeypatch):
    monkeypatch.setitem(lab.BASE, file, "0" * 64)
    with pytest.raises(ValueError):
        lab.render(NS)


def test_refuse_different_learning_case_hash(monkeypatch):
    monkeypatch.setattr(lab, "INJECTION", "0" * 64)
    with pytest.raises(ValueError):
        lab.render(NS)
