"""Offline checks only. Inspect the rendered Python without executing it."""

import ast

import pytest

from experiments.business.recommendation_probe_pod import IMAGE
from experiments.business.restart_owner_pod import render

NS = "sop-restart-abcdef012345"


@pytest.mark.parametrize(
    "namespace",
    [
        None,
        True,
        1000,
        NS.encode(),
        [],
        "",
        "default",
        "sop-trace-abcdef012345",
        "sop-restart-ABCDEF012345",
        "sop-restart-abcdef01234g",
        NS[:-1],
        NS + "0",
        NS + "\n",
        "../" + NS,
    ],
)
def test_rejects_other_namespaces(namespace):
    with pytest.raises(ValueError):
        render(namespace, "telemetry")


@pytest.mark.parametrize(
    "aux",
    [
        None,
        False,
        [],
        b"telemetry",
        "server",
        "helper",
        "LOG-SHIPPER",
        "telemetry\n",
        "",
    ],
)
def test_rejects_other_container_names(aux):
    with pytest.raises(ValueError):
        render(NS, aux)


def _check_program(container, should_exit):
    name = container["name"]
    *prefix, program = container["command"]
    assert prefix == ["python", "-I", "-S", "-B", "-u", "-c"]
    imports, marker, running, wait = ast.parse(program).body
    assert ast.unparse(imports) == "import time"
    assert isinstance(marker, ast.Try) and not marker.finalbody
    assert ast.unparse(marker.body[0]) == "open('/state/started', 'x').close()"
    assert len(marker.body) == 1
    (already_started,) = marker.handlers
    assert ast.unparse(already_started.type) == "FileExistsError"
    assert len(already_started.body) == 1
    assert isinstance(already_started.body[0], ast.Pass)
    (first_start,) = marker.orelse
    assert isinstance(first_start, ast.If) and not first_start.orelse
    assert ast.literal_eval(first_start.test) is should_exit
    message, failure = first_start.body
    assert ast.unparse(message) == f"print('EXIT {name}')"
    assert ast.unparse(failure) == "raise SystemExit(17)"
    assert ast.unparse(running) == f"print('RUN {name}')"
    assert ast.unparse(wait) == "time.sleep(200)"


@pytest.mark.parametrize(
    "aux, expected",
    [
        ("log-shipper", [(False, False), (True, False), (False, True), (True, True)]),
        ("telemetry", [(True, True), (False, True), (True, False), (False, False)]),
    ],
)
def test_order_is_independent_of_container_declaration(aux, expected):
    ns, pods = render(NS, aux)
    assert ns == {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {"name": NS, "labels": {"batch": NS}},
    }
    assert isinstance(pods, list) and len(pods) == 4
    for index, (pod, pattern) in enumerate(zip(pods, expected, strict=True), 1):
        assert pod["apiVersion"] == "v1" and pod["kind"] == "Pod"
        assert pod["metadata"] == {
            "namespace": NS,
            "name": f"sample-{index}",
            "labels": {"batch": NS},
        }
        spec = pod["spec"]
        assert spec["restartPolicy"] == "OnFailure"
        assert spec["activeDeadlineSeconds"] == 180
        assert spec["terminationGracePeriodSeconds"] == 2
        assert spec["automountServiceAccountToken"] is False
        assert spec["enableServiceLinks"] is False
        assert spec["dnsPolicy"] == "None"
        assert spec["dnsConfig"] == {"nameservers": ["127.0.0.1"]}
        assert not any(
            spec.get(k) for k in ("hostNetwork", "hostPID", "hostIPC", "initContainers")
        )
        assert spec["securityContext"] == {
            "runAsNonRoot": True,
            "runAsGroup": 1000,
            "runAsUser": 1000,
            "fsGroup": 1000,
            "seccompProfile": {"type": "RuntimeDefault"},
        }
        names = ["server", aux]
        assert spec["volumes"] == [
            {"name": name, "emptyDir": {"medium": "Memory", "sizeLimit": "64Ki"}}
            for name in names
        ]
        assert [c["name"] for c in spec["containers"]] == names
        for container, exit_once in zip(spec["containers"], pattern, strict=True):
            assert container.keys() == {
                "name",
                "image",
                "imagePullPolicy",
                "securityContext",
                "resources",
                "command",
                "volumeMounts",
            }
            assert container["image"] == IMAGE
            assert container["imagePullPolicy"] == "Never"
            assert container["volumeMounts"] == [
                {"name": container["name"], "mountPath": "/state"}
            ]
            assert container["securityContext"] == {
                "allowPrivilegeEscalation": False,
                "privileged": False,
                "readOnlyRootFilesystem": True,
                "capabilities": {"drop": ["ALL"]},
            }
            assert container["resources"] == {
                "requests": {"cpu": "10m", "memory": "16Mi"},
                "limits": {"cpu": "150m", "memory": "64Mi"},
            }
            _check_program(container, exit_once)


def test_rendered_containers_do_not_share_mutable_permissions():
    _, pods = render(NS, "log-shipper")
    containers = [c for p in pods for c in p["spec"]["containers"]]
    containers[0]["securityContext"]["capabilities"]["drop"].clear()
    for container in containers[1:]:
        assert container["securityContext"]["capabilities"]["drop"] == ["ALL"]
