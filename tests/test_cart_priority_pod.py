"""Review the disposable frontend manifest without executing its reader."""

from unittest.mock import Mock

import pytest

from experiments.business import cart_priority_pod as spec

NAMESPACE = "sop-trace-0123456789ab"
PREFIX = "us-central1-docker.pkg.dev/google-samples/microservices-demo/"


@pytest.mark.parametrize("order", ["forward", "reverse"])
def test_local_pair(monkeypatch, order):
    assert spec.WORKER.name == "cart_priority_worker.py"
    worker = Mock()
    script = "raise AssertionError('只生成清单')\n"
    worker.read_text.return_value = script
    monkeypatch.setattr(spec, "WORKER", worker)
    ns, pod = spec.render(NAMESPACE, order)
    worker.read_text.assert_called_once_with(encoding="utf8")
    assert ns["kind"] == "Namespace"
    assert ns["metadata"]["name"] == pod["metadata"]["namespace"] == NAMESPACE
    assert pod["kind"] == "Pod"
    assert pod["metadata"]["name"] == spec.NAME == "cart-priority"
    for obj in (ns, pod):
        assert obj["metadata"]["labels"] == {"batch": NAMESPACE, "study": spec.NAME}

    config = pod["spec"]
    assert config["dnsPolicy"] == "None"
    assert config["dnsConfig"] == {"nameservers": ["127.0.0.1"]}
    assert config["enableServiceLinks"] is False
    assert config["automountServiceAccountToken"] is False
    assert config["restartPolicy"] == "Never"
    assert config["activeDeadlineSeconds"] == 200
    assert config["terminationGracePeriodSeconds"] == 5
    assert config["securityContext"] == {
        "fsGroup": 1000,
        "runAsUser": 1000,
        "runAsGroup": 1000,
        "runAsNonRoot": True,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    assert set(config).isdisjoint(
        {
            "serviceAccountName",
            "volumes",
            "hostNetwork",
            "hostPID",
            "hostIPC",
            "initContainers",
        }
    )
    server, reader = config["containers"]
    common = {"name", "image", "imagePullPolicy", "securityContext", "resources"}
    assert set(server) == common | {"env"}
    assert set(reader) == common | {"command"}
    for container in (server, reader):
        assert container["imagePullPolicy"] == "Never"
        assert container["securityContext"] == {
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
            "privileged": False,
            "readOnlyRootFilesystem": True,
        }
    assert server["name"] == "server"
    assert server["image"] == PREFIX + "frontend:v0.10.3"
    assert server["resources"] == {
        "requests": {"cpu": "100m", "memory": "64Mi"},
        "limits": {"cpu": "200m", "memory": "128Mi"},
    }
    assert len(server["env"]) == 14
    assert {entry["name"]: entry["value"] for entry in server["env"]} == {
        "LISTEN_ADDR": "127.0.0.1",
        "PORT": "8080",
        "ENV_PLATFORM": "local",
        "ENABLE_TRACING": "0",
        "ENABLE_PROFILER": "0",
        "GCE_METADATA_HOST": "127.0.0.1:14555",
        "PRODUCT_CATALOG_SERVICE_ADDR": "127.0.0.1:13550",
        "CURRENCY_SERVICE_ADDR": "127.0.0.1:13550",
        "CART_SERVICE_ADDR": "127.0.0.1:13550",
        "RECOMMENDATION_SERVICE_ADDR": "127.0.0.1:13550",
        "SHIPPING_SERVICE_ADDR": "127.0.0.1:13550",
        "CHECKOUT_SERVICE_ADDR": "127.0.0.1:13550",
        "AD_SERVICE_ADDR": "127.0.0.1:13550",
        "SHOPPING_ASSISTANT_SERVICE_ADDR": "127.0.0.1:13550",
    }
    assert reader["name"] == "reader"
    assert reader["image"] == PREFIX + "recommendationservice:v0.10.3"
    assert reader["resources"]["limits"] == {"cpu": "500m", "memory": "256Mi"}
    assert reader["command"] == ["python", "-B", "-u", "-c", script, order]


@pytest.mark.parametrize(
    "order", [None, True, 1, [], "", "Forward", "reverse\n", "both"]
)
def test_rejects_unknown_order(order):
    with pytest.raises(ValueError, match="order"):
        spec.render(NAMESPACE, order)


@pytest.mark.parametrize(
    "namespace", ["boutique", "sop-trace-123", NAMESPACE.upper(), None]
)
def test_requires_disposable_namespace(namespace):
    with pytest.raises(ValueError, match="namespace"):
        spec.render(namespace, "forward")


@pytest.mark.parametrize(
    ("before", "after", "error"),
    [
        ("frontend:v0.10.3", "frontend:latest", "image"),
        ("SHOPPING_ASSISTANT_SERVICE_ADDR", "OTHER_SERVICE_ADDR", "addresses"),
        ("readOnlyRootFilesystem: true", "readOnlyRootFilesystem: false", "security"),
    ],
)
def test_rejects_changed_frontend(monkeypatch, before, after, error):
    source = spec.base.BASE.read_text(encoding="utf8")
    start, label, rest = source.partition("name: frontend\n")
    assert label and before in rest
    changed = Mock()
    changed.read_text.return_value = start + label + rest.replace(before, after, 1)
    monkeypatch.setattr(spec.base, "BASE", changed)
    with pytest.raises(ValueError, match=error):
        spec.render(NAMESPACE, "forward")
