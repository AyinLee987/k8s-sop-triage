from copy import deepcopy

import pytest

from scripts import release_receipts as unit


def fixture():
    def body(kind, name, uid):
        return {
            "kind": kind,
            "metadata": {
                "name": name,
                "uid": uid,
                "namespace": "boutique",
                "creationTimestamp": "2026-12-01T00:01:01Z",
            },
        }

    def ctrl(name, uid, kind):
        return [{"name": name, "uid": uid, "kind": kind, "controller": True}]

    def spec(cpu):
        return {
            "containers": [
                {"name": "proxy", "resources": {"limits": {"cpu": "42m"}}},
                {"name": "server", "resources": {"limits": {"cpu": cpu}}},
            ]
        }

    def release(n, copies, cpu):
        obj = body("ReplicaSet", f"r{n}", f"x{n}")
        obj["metadata"].update(
            annotations={unit.REV: str(n)},
            ownerReferences=ctrl("frontend", "app", "Deployment"),
        )
        obj.update(
            spec={"replicas": copies, "template": {"spec": spec(cpu)}},
            status={"replicas": copies},
        )
        return obj

    pod = body("Pod", "example", "pod1")
    pod["metadata"]["ownerReferences"] = ctrl("r2", "x2", "ReplicaSet")
    pod.update(
        spec=spec("25m"),
        status={
            "phase": "Running",
            "containerStatuses": [{"name": "server", "ready": True}],
        },
    )
    dep = body("Deployment", "frontend", "app")
    dep["metadata"]["annotations"] = {unit.REV: "2"}
    dep["spec"] = {"template": {"spec": spec("25m")}}
    return [release(1, 0, "200m"), release(2, 1, "25m")], [pod], [dep]


def test_server_limit_linked_to_live_replica():
    data = fixture()
    row = unit.analyze(*data)["frontend"]
    assert (
        row["active"]
        and row["drop"]
        and row["old"] == 200
        and row["pod"] == row["server"] == 25
    )
    assert unit.analyze(*data[:2], [])["frontend"]["reported"] is False
    assert unit.analyze(*data[:2], [])["frontend"]["drop"]


@pytest.mark.parametrize(
    "mode",
    [
        "owner",
        "revision",
        "not_current",
        "no_limit",
        "no_name",
        "mismatch",
        "not_ready",
        "not_running",
        "deploy",
        "other_owner",
        "pod_source",
    ],
)
def test_incomplete_or_contradictory_observations_never_emit(mode):
    rs, pods, deps = fixture()
    old, cur = rs
    (pod,) = pods
    if mode == "owner":
        old["metadata"]["ownerReferences"][0]["uid"] = "other"
    elif mode == "revision":
        old["metadata"]["annotations"][unit.REV] = "99"
    elif mode == "not_current":
        cur["status"]["replicas"] = 0
    elif mode == "no_limit":
        del old["spec"]["template"]["spec"]["containers"][1]["resources"]
    elif mode == "no_name":
        old["spec"]["template"]["spec"]["containers"][1]["name"] = "worker"
    elif mode == "mismatch":
        pod["spec"]["containers"][1]["resources"]["limits"]["cpu"] = "100m"
    elif mode == "not_ready":
        pod["status"]["containerStatuses"][0]["ready"] = False
    elif mode == "not_running":
        pod["status"]["phase"] = "Pending"
    elif mode == "deploy":
        deps[0]["metadata"]["uid"] = "unrelated"
    elif mode == "other_owner":
        pod["metadata"]["ownerReferences"][0]["uid"] = "missing"
    elif mode == "pod_source":
        other = deepcopy(pod)
        other["metadata"].update(name="another", uid="second")
        pods.append(other)
    row = unit.analyze(rs, pods, deps)["frontend"]
    assert not row["drop"]


def test_ambiguous_or_foreign_objects_are_rejected():
    rs, pods, deps = fixture()
    with pytest.raises(ValueError):
        unit.analyze(rs * 2, pods, deps)
    pods[0]["metadata"]["namespace"] = "unrelated"
    with pytest.raises(ValueError):
        unit.analyze(rs, pods, deps)


def test_milli_units_only_in_limits():
    spec = {
        "containers": [{"name": "server", "resources": {"requests": {"cpu": "50m"}}}]
    }
    assert unit.limit(spec) == (True, None)
    spec["containers"][0]["resources"]["limits"] = {"cpu": "1"}
    assert unit.limit(spec) == (True, 1000)
    spec["containers"][0]["resources"]["limits"] = {"cpu": "50"}
    assert unit.limit(spec) == (True, 50000)
    spec["containers"] *= 2
    assert unit.limit(spec) == (False, None)
