"""Check the catalog manifest with synthetic worker text and no Kubernetes calls."""

from unittest.mock import Mock

import pytest

from experiments.business import catalog_boundary_pod as spec

NAMESPACE = "sop-catalog-0123456789ab"
PREFIX = "us-central1-docker.pkg.dev/google-samples/microservices-demo/"


@pytest.mark.parametrize(
    ("mode", "latency"),
    [
        ("baseline", None),
        ("internal", "205ms"),
        ("relay", None),
        ("split", "102ms"),
        ("detail", None),
        ("second", None),
    ],
)
def test_render_isolated_pair(monkeypatch, mode, latency):
    assert spec.WORKER.name == "catalog_boundary_worker.py"
    worker = Mock()
    script = "raise AssertionError('render only')\n"
    worker.read_text.return_value = script
    monkeypatch.setattr(spec, "WORKER", worker)
    ns, pod = spec.render(NAMESPACE, mode)
    worker.read_text.assert_called_once_with(encoding="utf8")
    assert ns["kind"] == "Namespace"
    assert pod["kind"] == "Pod"
    assert ns["metadata"]["name"] == pod["metadata"]["namespace"] == NAMESPACE
    assert pod["metadata"]["name"] == spec.NAME == "catalog-boundary"
    for obj in (ns, pod):
        assert obj["metadata"]["labels"] == {"batch": NAMESPACE, "study": spec.NAME}
    server, reader = pod["spec"]["containers"]
    assert pod["spec"] == {
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "restartPolicy": "Never",
        "activeDeadlineSeconds": 180,
        "terminationGracePeriodSeconds": 5,
        "securityContext": {
            "fsGroup": 1000,
            "runAsUser": 1000,
            "runAsGroup": 1000,
            "runAsNonRoot": True,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "containers": [server, reader],
    }
    common = {"name", "image", "imagePullPolicy", "resources", "securityContext"}
    assert set(server) == common | {"env", "ports"}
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
    assert server["image"] == PREFIX + "productcatalogservice:v0.10.3"
    assert server["ports"] == [{"containerPort": 3550}]
    assert server["resources"] == {
        "requests": {"cpu": "100m", "memory": "64Mi"},
        "limits": {"cpu": "200m", "memory": "128Mi"},
    }
    expected = {
        "PORT": "3550",
        "DISABLE_PROFILER": "1",
        "ENABLE_TRACING": "1",
        "COLLECTOR_SERVICE_ADDR": "127.0.0.1:14317",
    }
    if latency:
        expected["EXTRA_LATENCY"] = latency
    assert len(server["env"]) == len(expected)
    assert {it["name"]: it["value"] for it in server["env"]} == expected
    assert reader["name"] == "reader"
    assert reader["image"] == PREFIX + "recommendationservice:v0.10.3"
    assert reader["resources"]["limits"] == {"cpu": "500m", "memory": "256Mi"}
    assert reader["command"] == ["python", "-B", "-u", "-c", script, mode]


@pytest.mark.parametrize(
    "namespace",
    [
        None,
        "boutique",
        "sop-trace-0123456789ab",
        NAMESPACE.upper(),
        NAMESPACE[:-1],
        NAMESPACE + "0",
        NAMESPACE + "\n",
        NAMESPACE + "/pod",
    ],
)
def test_only_temporary_namespaces(namespace):
    with pytest.raises(ValueError, match="namespace"):
        spec.render(namespace, "baseline")


@pytest.mark.parametrize(
    "mode", ["", "Internal", "detail\n", "205ms", "first", None, False, []]
)
def test_only_registered_modes(mode):
    with pytest.raises(ValueError, match="mode"):
        spec.render(NAMESPACE, mode)


@pytest.mark.parametrize("image", ["productcatalogservice", "recommendationservice"])
def test_rejects_modified_image(monkeypatch, image):
    original = spec.base.BASE.read_text(encoding="utf8")
    changed = Mock()
    changed.read_text.return_value = original.replace(
        image + ":v0.10.3", image + ":latest"
    )
    monkeypatch.setattr(spec.base, "BASE", changed)
    with pytest.raises(ValueError, match="image"):
        spec.render(NAMESPACE, "relay")


def test_rejects_weakened_catalog_security(monkeypatch):
    original = spec.base.BASE.read_text(encoding="utf8")
    prefix, name, rest = original.partition("name: productcatalogservice\n")
    assert name
    changed = Mock()
    changed.read_text.return_value = (
        prefix
        + name
        + rest.replace(
            "readOnlyRootFilesystem: true", "readOnlyRootFilesystem: false", 1
        )
    )
    monkeypatch.setattr(spec.base, "BASE", changed)
    with pytest.raises(ValueError, match="catalog image or security"):
        spec.render(NAMESPACE, "split")
