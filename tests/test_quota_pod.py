"""Offline checks for the quota crossover. No worker execution or Kubernetes client."""

import json
import random
from copy import deepcopy
from pathlib import Path

import pytest

from experiments.business import quota_pod as quota
from experiments.business.recommendation_probe_pod import IMAGE

NS = "quota-cross-f0e0c0a01234"
UID = "e928d23d-25ae-4404-b326-ca7ea77866e1"
NAMES = ("server", "shipper", "reader")
PODS = ("east", "south", "west")
PLAN = [
    {"east": "service", "south": "side", "west": "base"},
    {"east": "base", "south": "service", "west": "side"},
    {"east": "side", "south": "base", "west": "service"},
]
CAPS = {
    "base": ("25m", "25m", "1"),
    "service": ("250m", "25m", "1"),
    "side": ("25m", "250m", "1"),
}


def test_plan_has_one_of_each_arm_per_period_and_per_pod():
    state = random.getstate()
    assert quota.NAMES == NAMES and quota.PODS == PODS
    assert quota.plan() == quota.plan() == PLAN
    assert random.getstate() == state
    for period in PLAN:
        assert set(period.values()) == CAPS.keys()
    for pod in PODS:
        assert {period[pod] for period in PLAN} == CAPS.keys()
    for arm, (server, side, _) in CAPS.items():
        assert quota.limits(arm) == {
            "server": int(server[:-1]),
            "shipper": int(side[:-1]),
            "reader": 1000,
        }
    with pytest.raises(ValueError):
        quota.limits("dual")


@pytest.fixture
def rendered():
    return quota.manifests(NS)


@pytest.mark.parametrize(
    "ns", [None, "default", NS.upper(), NS[:-1], NS + "0", NS + "\n", NS[:-1] + "x"]
)
def test_only_temporary_namespace(ns):
    with pytest.raises(ValueError):
        quota.manifests(ns)


def test_restricted_no_service_dependencies_and_no_extra_probes(rendered):
    ns, pods = rendered
    worker = (
        Path(quota.__file__).with_name("quota_worker.py").read_text(encoding="utf8")
    )
    assert worker.strip()
    labels = {"experiment": NS, "app.kubernetes.io/name": "quota-cross"}
    assert ns["kind"] == "Namespace" and ns["metadata"]["name"] == NS
    assert ns["metadata"]["labels"] == {
        **labels,
        "pod-security.kubernetes.io/enforce": "restricted",
    }
    assert tuple(p["metadata"]["name"] for p in pods) == PODS
    for pod in pods:
        name = pod["metadata"]["name"]
        assert pod["kind"] == "Pod" and pod["metadata"] == {
            "name": name,
            "namespace": NS,
            "labels": labels,
        }
        spec = pod["spec"]
        assert spec["activeDeadlineSeconds"] == 360 and spec["restartPolicy"] == "Never"
        assert (
            spec["automountServiceAccountToken"] is spec["enableServiceLinks"] is False
        )
        assert not any(
            spec.get(k)
            for k in ("hostNetwork", "hostPID", "hostIPC", "volumes", "initContainers")
        )
        ctx = spec["securityContext"]
        assert ctx["runAsNonRoot"] and ctx["runAsUser"] > 0
        assert ctx["seccompProfile"] == {"type": "RuntimeDefault"}
        containers = spec["containers"]
        assert tuple(c["name"] for c in containers) == NAMES
        assert (
            tuple(c["resources"]["limits"]["cpu"] for c in containers)
            == CAPS[PLAN[0][name]]
        )
        for c in containers:
            assert c["image"] == IMAGE and c["imagePullPolicy"] == "Never"
            assert not any(
                k in c
                for k in ("volumeMounts", "livenessProbe", "readinessProbe", "envFrom")
            )
            assert c["securityContext"] == {
                "allowPrivilegeEscalation": False,
                "capabilities": {"drop": ["ALL"]},
                "privileged": False,
                "readOnlyRootFilesystem": True,
            }
            if c["name"] == "reader":
                assert "resizePolicy" not in c
            else:
                assert c["resources"]["requests"]["cpu"] == "20m"
                assert c["resizePolicy"] == [
                    {"resourceName": "cpu", "restartPolicy": "NotRequired"}
                ]
        server = containers[0]
        assert "command" not in server and "args" not in server
        assert {v["name"]: v["value"] for v in server["env"]} == {
            "PORT": "8080",
            "DISABLE_PROFILER": "1",
            "ENABLE_TRACING": "0",
            "PRODUCT_CATALOG_SERVICE_ADDR": "127.0.0.1:13550",
        }
        for helper in containers[1:]:
            assert helper["command"] == [
                "python",
                "-B",
                "-u",
                "-c",
                worker,
                helper["name"],
            ]
    assert json.loads(json.dumps(pods)) == pods


def _apply(pod, patch):
    # Small independent interpreter for the generated test/replace subset.
    result = deepcopy(pod)
    for op in patch:
        parent = result
        *parts, key = op["path"].lstrip("/").split("/")
        for part in parts:
            parent = parent[int(part)] if isinstance(parent, list) else parent[part]
        if op["op"] == "test":
            if parent[key] != op["value"]:
                raise ValueError("precondition failed")
        else:
            assert op["op"] == "replace" and key in parent
            parent[key] = op["value"]
    return result


def test_resize_is_guarded_and_only_changes_the_required_cpu_caps(rendered):
    _, pods = rendered
    for pod in pods:
        pod["metadata"]["uid"] = UID
        name = pod["metadata"]["name"]
        for phase in (1, 2):
            patch = quota.resize_patch(name, UID, phase)
            assert [op["op"] for op in patch[:7]] == ["test"] * 7
            guards = {"/metadata/uid": UID}
            for i, old_cpu in enumerate(CAPS[PLAN[phase - 1][name]]):
                guards[f"/spec/containers/{i}/name"] = NAMES[i]
                guards[f"/spec/containers/{i}/resources/limits/cpu"] = old_cpu
            assert {op["path"]: op["value"] for op in patch[:7]} == guards
            assert all(op["op"] == "replace" for op in patch[7:])
            assert len({op["path"] for op in patch[7:]}) == len(patch) - 7
            expected = deepcopy(pod)
            changed = set()
            for i, cap in enumerate(CAPS[PLAN[phase][name]]):
                limits = expected["spec"]["containers"][i]["resources"]["limits"]
                if limits["cpu"] != cap:
                    changed.add(f"/spec/containers/{i}/resources/limits/cpu")
                    limits["cpu"] = cap
            assert {op["path"] for op in patch[7:]} == changed
            assert _apply(pod, patch) == expected
            with pytest.raises(ValueError, match="precondition"):
                _apply(pod | {"metadata": {"uid": "replaced"}}, patch)
            with pytest.raises(ValueError, match="precondition"):
                _apply(expected, patch)
            pod = expected


@pytest.mark.parametrize(
    ("pod", "uid", "phase"),
    [
        ("other", UID, 1),
        ("east", None, 1),
        ("south", "", 2),
        ("east", "  ", 1),
        ("east", UID, 0),
        ("west", UID, 3),
        ("east", UID, True),
        ("west", UID, 1.0),
    ],
)
def test_reject_bad_patch_target(pod, uid, phase):
    with pytest.raises(ValueError):
        quota.resize_patch(pod, uid, phase)
