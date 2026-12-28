"""Use only synthetic resources to check the offline incident projection."""

import copy
import json

import pytest

from scripts.incident_projection import project

NS = "shop-fixture"
CUT = "2026-06-25T10:20:40Z"
REV = "deployment.kubernetes.io/revision"
TAG = "DO_NOT_RETAIN"


def resource(kind):
    return {
        "kind": kind,
        "apiVersion": "apps/v1" if kind in ("Deployment", "ReplicaSet") else "v1",
        "metadata": {
            "name": "example",
            "namespace": NS,
            "uid": "fixture-id",
            "creationTimestamp": CUT,
            "labels": {"app": "test", "plugin": TAG},
            "annotations": {REV: "12", "config": TAG},
            "ownerReferences": [
                {"kind": "Secret", "name": TAG},
                {
                    "kind": "ReplicaSet",
                    "name": "demo-v1",
                    "uid": "revision",
                    "controller": True,
                },
            ],
            "managedFields": [{"manager": TAG}],
        },
        "data": {"abc": TAG},
    }


def one(kind, obj):
    before = copy.deepcopy(obj)
    [out] = project(kind, [obj], NS, CUT)
    assert obj == before
    text = json.dumps(out)
    assert TAG not in text and "Secret" not in text and "valueFrom" not in text
    assert out["metadata"]["labels"]["app"] == "test"
    assert out["metadata"]["annotations"] == {REV: "12"}
    assert out["metadata"]["namespace"] == NS
    assert out["metadata"]["ownerReferences"] == [
        {"kind": "ReplicaSet", "name": "demo-v1", "uid": "revision", "controller": True}
    ]
    return out


@pytest.mark.parametrize(
    "kind,api",
    [("Deployment", "deployments"), ("ReplicaSet", "replicasets"), ("Pod", "pods")],
)
def test_scoped_target_and_release_survive_projection(kind, api):
    obj = resource(kind)
    keep = [
        {"name": "PAYMENT_SERVICE_ADDR", "value": "stub:8080"},
        {
            "name": "PRODUCT_CATALOG_SERVICE_ADDR",
            "value": f"inventory.{NS}.svc.cluster.local:5000",
        },
        {"name": "RELEASE_TAG", "value": "2026.06.01-2"},
        {"name": "PORT", "value": "8081"},
    ]
    hide = [
        {"name": "PRIVATE_KEY_ADDR", "value": "credential:9999"},
        {"name": "PAYMENT_SERVICE_ADDR", "value": f"https://user:{TAG}@service"},
        {"name": "SOMETHING_SECRET", "value": TAG},
        {"name": "PORT", "value": "invalid"},
        {"name": "PORT", "value": "4321", "valueFrom": {"secretKeyRef": {"name": TAG}}},
    ]
    spec = {
        "serviceAccountName": TAG,
        "volumes": [{"name": TAG}],
        "imagePullSecrets": [{"name": TAG}],
        "containers": [
            {
                "name": "server",
                "env": keep + hide,
                "envFrom": [{"secretRef": {"name": TAG}}],
                "command": ["python", "-c", TAG],
                "args": [TAG],
                "volumeMounts": [{"name": TAG}],
                "resources": {
                    "limits": {"cpu": "250m", "memory": "128Mi", "vendor": TAG}
                },
                "readinessProbe": {
                    "httpGet": {
                        "port": 5050,
                        "httpHeaders": [{"name": "Authorization", "value": TAG}],
                    }
                },
            }
        ],
    }
    obj["spec"] = (
        spec
        if api == "pods"
        else {"template": {"metadata": {"annotations": {"inline": TAG}}, "spec": spec}}
    )
    out = one(api, obj)
    body = out["spec"] if api == "pods" else out["spec"]["template"]["spec"]
    server = body["containers"][0]
    assert server["env"] == keep
    assert server["resources"] == {"limits": {"cpu": "250m", "memory": "128Mi"}}
    assert server["readinessProbe"] == {"httpGet": {"port": 5050}}
    assert "args" not in server and "command" not in server


def test_status_without_termination_text():
    pod = resource("Pod")
    pod["status"] = {
        "phase": "Running",
        "message": TAG,
        "conditions": [{"type": "Ready", "status": "False", "message": TAG}],
        "containerStatuses": [
            {
                "name": "server",
                "ready": False,
                "restartCount": 2,
                "lastState": {
                    "terminated": {
                        "exitCode": 137,
                        "reason": "OOMKilled",
                        "message": TAG,
                    }
                },
                "state": {"waiting": {"reason": "CrashLoopBackOff", "message": TAG}},
            }
        ],
    }
    status = one("pods", pod)["status"]
    assert status["conditions"] == [{"type": "Ready", "status": "False"}]
    assert status["containerStatuses"][0]["lastState"]["terminated"] == {
        "exitCode": 137,
        "reason": "OOMKilled",
    }


def test_routing_and_target_pods():
    service = resource("Service")
    service["spec"] = {
        "selector": {"app": "test", "other": TAG},
        "ports": [{"port": 8080, "targetPort": "grpc", "unexpected": TAG}],
    }
    assert one("services", service)["spec"] == {
        "selector": {"app": "test"},
        "ports": [{"port": 8080, "targetPort": "grpc"}],
    }
    target = {"kind": "Pod", "namespace": NS, "name": "test-pod", "uid": "pod-uid"}
    end = resource("Endpoints")
    end["subsets"] = [
        {
            "addresses": [{"ip": "10.1.0.4", "targetRef": target}],
            "notReadyAddresses": [{"ip": "10.1.0.5"}],
            "ports": [{"port": 8080}],
        }
    ]
    assert one("endpoints", end)["subsets"] == end["subsets"]
    page = resource("EndpointSlice")
    page["metadata"]["labels"]["kubernetes.io/service-name"] = "test"
    page["endpoints"] = [
        {
            "targetRef": target,
            "addresses": ["10.1.0.4"],
            "conditions": {"ready": True, "serving": False},
            "hints": TAG,
        }
    ]
    reply = one("endpointslices", page)
    assert reply["metadata"]["labels"]["kubernetes.io/service-name"] == "test"
    assert (
        reply["endpoints"][0]["targetRef"] == target
        and reply["endpoints"][0]["conditions"]["serving"] is False
    )


@pytest.mark.parametrize("key", ["involvedObject", "regarding"])
def test_event_preserves_reference_and_reason_only(key):
    ev = resource("Event")
    ev.update(
        {
            "message": TAG,
            "note": TAG,
            "reason": "Unhealthy",
            "count": 7,
            key: {"kind": "Pod", "name": "test", "namespace": NS},
        }
    )
    out = one("events", ev)
    assert out[key] == ev[key] and out["count"] == 7 and out["reason"] == "Unhealthy"
    ev[key]["namespace"] = "other"
    with pytest.raises(ValueError):
        project("events", [ev], NS, CUT)
    ev[key] = {"kind": "Secret", "name": "hidden", "namespace": NS}
    assert project("events", [ev], NS, CUT) == []


@pytest.mark.parametrize(
    "stamp,count",
    [
        ("2026-06-25T10:20:39.999999999Z", 1),
        (CUT, 1),
        ("2026-06-25T10:20:40.000000000Z", 1),
        ("2026-06-25T10:20:40.000000001Z", 0),
    ],
)
def test_creation_time_inclusive(stamp, count):
    item = resource("Pod")
    item["metadata"]["creationTimestamp"] = stamp
    assert len(project("pods", [item], NS, CUT)) == count


@pytest.mark.parametrize(
    "replacement",
    [
        {"namespace": "other"},
        {"namespace": ""},
        {"name": None},
        {"creationTimestamp": "2026-02-30T00:00:00Z"},
        {"namespace": "other", "creationTimestamp": "2030-01-01T00:00:00Z"},
    ],
)
def test_bad_identity_invalidates_batch_even_if_created_later(replacement):
    item = resource("Pod")
    item["metadata"].update(replacement)
    with pytest.raises(ValueError):
        project("pods", [resource("Pod"), item], NS, CUT)


@pytest.mark.parametrize(
    "api,items,namespace,cutoff",
    [
        ("secrets", [], NS, CUT),
        ("pods", [resource("Service")], NS, CUT),
        ("pods", [None], NS, CUT),
        ("pods", [], NS, "2026-06-25"),
        ("pods", [], "a b", CUT),
        ("pods", [], NS, "2026-06-25T10:20:40.000Z"),
    ],
)
def test_wrong_scope(api, items, namespace, cutoff):
    with pytest.raises(ValueError):
        project(api, items, namespace, cutoff)
