"""Check the trace probe manifest without starting a worker or accessing Kubernetes."""

from unittest.mock import Mock

import pytest

from experiments.business import recommendation_probe_pod as spec

NAMESPACE = "sop-trace-0123456789ab"


def test_bounded_loopback_pair():
    assert spec.WORKER.name == "recommendation_probe_worker.py"
    namespace, workload = spec.render(NAMESPACE)
    assert namespace["kind"] == "Namespace"
    assert namespace["metadata"]["name"] == NAMESPACE
    assert workload["kind"] == "Pod"
    assert workload["metadata"]["namespace"] == NAMESPACE
    assert workload["metadata"]["name"] == spec.NAME == "recommendation-check"
    for obj in (namespace, workload):
        assert obj["metadata"]["labels"]["batch"] == NAMESPACE

    pod = workload["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert pod["enableServiceLinks"] is False
    assert pod["activeDeadlineSeconds"] == 200
    assert pod["restartPolicy"] == "Never"
    assert pod["terminationGracePeriodSeconds"] == 5
    assert pod["securityContext"] == {
        "runAsNonRoot": True,
        "runAsUser": 1000,
        "runAsGroup": 1000,
        "fsGroup": 1000,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    assert not set(pod).intersection(
        {
            "volumes",
            "serviceAccountName",
            "hostNetwork",
            "hostPID",
            "hostIPC",
            "initContainers",
        }
    )
    server, reader = pod["containers"]
    assert [server["name"], reader["name"]] == ["server", "reader"]
    for container in (server, reader):
        assert container["image"] == (
            "us-central1-docker.pkg.dev/google-samples/microservices-demo/"
            "recommendationservice:v0.10.3"
        )
        assert container["imagePullPolicy"] == "Never"
        assert container["securityContext"] == {
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
            "privileged": False,
            "readOnlyRootFilesystem": True,
        }
        assert not set(container).intersection(
            {
                "envFrom",
                "volumeMounts",
                "args",
                "readinessProbe",
                "livenessProbe",
                "startupProbe",
                "lifecycle",
            }
        )
    assert "command" not in server
    assert server["ports"] == [{"containerPort": 8080}]
    assert server["resources"] == {
        "requests": {"cpu": "100m", "memory": "220Mi"},
        "limits": {"cpu": "200m", "memory": "450Mi"},
    }
    assert server["env"] == [
        {"name": "PORT", "value": "8080"},
        {"name": "DISABLE_PROFILER", "value": "1"},
        {"name": "PRODUCT_CATALOG_SERVICE_ADDR", "value": "127.0.0.1:13550"},
        {"name": "ENABLE_TRACING", "value": "1"},
        {"name": "COLLECTOR_SERVICE_ADDR", "value": "127.0.0.1:14317"},
    ]
    assert "env" not in reader and "ports" not in reader
    assert reader["resources"]["limits"] == {"cpu": "500m", "memory": "256Mi"}
    assert reader["command"] == [
        "python",
        "-B",
        "-u",
        "-c",
        spec.WORKER.read_text(encoding="utf8"),
    ]
    assert "$(" not in reader["command"][-1]


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "default",
        "boutique",
        "sop-probes-0123456789ab",
        "sop-trace-0123456789AB",
        "sop-trace-0123456789a",
        "sop-trace-0123456789abc",
        NAMESPACE + "\n",
        NAMESPACE + "/pod",
    ],
)
def test_rejects_non_disposable_namespace(bad):
    with pytest.raises(ValueError, match="namespace"):
        spec.render(bad)


@pytest.mark.parametrize(
    "original, replacement",
    [
        ("recommendationservice:v0.10.3", "recommendationservice:latest"),
        ("readOnlyRootFilesystem: true", "readOnlyRootFilesystem: false"),
    ],
)
def test_rejects_unexpected_source(monkeypatch, original, replacement):
    manifest = spec.BASE.read_text(encoding="utf8")
    base = Mock()
    base.read_text.return_value = manifest.replace(original, replacement)
    monkeypatch.setattr(spec, "BASE", base)
    with pytest.raises(ValueError, match="image or security"):
        spec.render(NAMESPACE)
