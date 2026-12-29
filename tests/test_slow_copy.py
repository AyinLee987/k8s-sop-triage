"""Offline checks for the FL04 release and Pod resize guards."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from experiments.business import incident_copy
from experiments.business import slow_copy as lab

NS = "sop-copy-0123456789ab"
CPU = "/spec/containers/0/resources/limits/cpu"


@pytest.fixture(scope="module")
def rendered():
    return lab.render(NS)


def test_reuse_only_the_restricted_base(rendered):
    ns, items, changes, symptom = rendered
    base, objects, _, _, other_symptom = incident_copy.render(NS)
    assert (ns, items) == (base, objects)
    assert symptom and symptom != other_symptom
    assert (
        ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"
    )
    assert all(o["metadata"]["namespace"] == NS for o in items)
    assert "PAYMENT_SERVICE_ADDR" not in json.dumps(changes)
    body = json.dumps(rendered)
    for forbidden in ("net-injector", "infra-tools", "kubectl", "netem", ".boutique."):
        assert forbidden not in body
    with pytest.raises(ValueError):
        lab.render("boutique")


def test_release_matches_exact_patch_order_and_local_image_policy(rendered):
    _, _, changes, symptom = rendered
    text = (lab.ROOT / "scenarios/boutique_v4.yaml").read_text(encoding="utf8")
    section = text.split("- id: FL04\n")[1].split("  confirm:")[0]
    (lesson,) = yaml.safe_load("- id: FL04\n" + section)
    assert symptom == lesson["symptom"]
    assert list(changes) == [
        "frontend",
        "recommendationservice",
        "checkoutservice",
        "cartservice",
    ]
    for i, (name, patch) in enumerate(changes.items()):
        args = lesson["inject"][2 * i]["kubectl"]
        assert args[4] == name
        expected = json.loads(args[-1])
        containers = expected["spec"]["template"]["spec"]["containers"]
        assert containers[0]["env"] == [{"name": "RELEASE_TAG", "value": lab.RELEASE}]
        if name == "cartservice":
            _, side = containers
            assert side["name"] == "log-shipper"
            assert side["resources"]["limits"]["cpu"] == "20m"
            assert side["securityContext"]["capabilities"]["drop"] == ["ALL"]
            side["imagePullPolicy"] = "Never"
        if name in ("frontend", "checkoutservice"):
            cpu = "25m" if name == "frontend" else "120m"
            assert containers[0]["resources"] == {
                "limits": {"cpu": cpu},
                "requests": {"cpu": cpu},
            }
        assert patch == expected


@pytest.mark.parametrize(
    "file,old,new",
    [
        ("boutique_v4.yaml", "- id: FL04\n", "- id: FL04\n  unexpected: true\n"),
        ("injector-boutique-v4-FL04.yaml", "205ms", "220ms"),
        ("injector-boutique-v4-FL04.yaml", "62ms", "61ms"),
        ("injector-boutique-v4-FL04.yaml", "productcatalogservice|", "frontend|"),
    ],
)
def test_changed_scenario_or_either_catalogue_rule_is_rejected(
    monkeypatch, file, old, new
):
    read = Path.read_text

    def changed(path, *args, **kwargs):
        text = read(path, *args, **kwargs)
        return text.replace(old, new, 1) if path.name == file else text

    monkeypatch.setattr(Path, "read_text", changed)
    with pytest.raises(ValueError):
        lab.render(NS)


@pytest.fixture
def pod(rendered):
    _, items, changes, _ = rendered
    frontend = next(
        obj
        for obj in items
        if obj["kind"] == "Deployment" and obj["metadata"]["name"] == "frontend"
    )
    p = deepcopy(frontend["spec"]["template"])
    p.update(apiVersion="v1", kind="Pod")
    p["metadata"].update(
        name="frontend-abc123-12345",
        namespace=NS,
        uid="original",
        resourceVersion="701",
    )
    (server,) = p["spec"]["containers"]
    (patch,) = changes["frontend"]["spec"]["template"]["spec"]["containers"]
    server["env"].extend(deepcopy(patch["env"]))
    for key in ("limits", "requests"):
        server["resources"][key].update(patch["resources"][key])
    p["status"] = {
        "phase": "Running",
        "containerStatuses": [
            {
                "name": "server",
                "ready": True,
                "restartCount": 0,
                "state": {"running": {"startedAt": "2026-12-28T12:00:00Z"}},
                "allocatedResources": {"cpu": "25m", "memory": "64Mi"},
                "resources": deepcopy(server["resources"]),
            }
        ],
    }
    return p


def test_round_trip_checks_instance_and_waits_for_real_cpu(pod):
    for before, target in (("25m", "200m"), ("200m", "25m")):
        assert lab.state(pod, before) and not lab.state(pod, target)
        snapshot = deepcopy(pod)
        *checks, change = lab.resize(pod, target)
        assert pod == snapshot
        assert all(x["op"] == "test" for x in checks)
        assert {x["path"]: x["value"] for x in checks} == {
            "/metadata/uid": "original",
            "/metadata/resourceVersion": "701",
            "/spec/containers/0/name": "server",
            "/spec/containers/0/resources/requests/cpu": "25m",
            CPU: before,
        }
        assert change == {"op": "replace", "path": CPU, "value": target}
        pod["spec"]["containers"][0]["resources"]["limits"]["cpu"] = target
        assert not lab.state(pod, target) and not lab.state(pod, before)
        with pytest.raises(ValueError):
            lab.resize(pod, before)
        pod["status"]["containerStatuses"][0]["resources"]["limits"]["cpu"] = target
        assert lab.state(pod, target)


@pytest.mark.parametrize("target", ["", "100m", "250m", "0.2", None])
def test_only_two_limits(pod, target):
    assert not lab.state(pod, target)
    with pytest.raises(ValueError):
        lab.resize(pod, target)


@pytest.mark.parametrize(
    "path,value",
    [
        ("metadata.namespace", "boutique"),
        ("metadata.labels.instance", "sop-copy-000000000000"),
        ("metadata.labels.study", "other"),
        ("metadata.labels.app", "cartservice"),
        ("metadata.uid", ""),
        ("metadata.deletionTimestamp", "2026-12-28T12:01:00Z"),
        ("spec.containers.0.name", "other"),
        ("spec.containers.0.env", []),
        ("spec.containers.0.resources.requests.cpu", "100m"),
        ("status.phase", "Pending"),
        ("status.containerStatuses.0.name", "other"),
        ("status.containerStatuses.0.ready", False),
        ("status.containerStatuses.0.restartCount", 1),
        ("status.containerStatuses.0.state", {"waiting": {}}),
        ("status.containerStatuses.0.resources", {}),
        ("status.containerStatuses.0.resources.requests.cpu", "100m"),
        ("status.containerStatuses.0.allocatedResources.cpu", "100m"),
        ("status.resize", "Deferred"),
        ("status.conditions", [{"type": "PodResizePending", "status": "True"}]),
        ("status.conditions", [{"type": "PodResizeInProgress", "status": "True"}]),
    ],
)
def test_unverified_or_pending_pod_is_rejected(pod, path, value):
    *keys, field = path.split(".")
    obj = pod
    for key in keys:
        obj = obj[int(key)] if isinstance(obj, list) else obj[key]
    obj[field] = value
    assert not lab.state(pod, "25m")
    with pytest.raises(ValueError):
        lab.resize(pod, "200m")


@pytest.mark.parametrize(
    "section,key", [("spec", "containers"), ("status", "containerStatuses")]
)
def test_only_one_container(pod, section, key):
    pod[section][key].append({"name": "extra"})
    assert not lab.state(pod, "25m")
    with pytest.raises(ValueError):
        lab.resize(pod, "200m")
