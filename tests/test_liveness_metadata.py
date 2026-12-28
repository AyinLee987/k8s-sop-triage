"""Continuity checks on hand-built Kubernetes metadata only."""

import pytest

from scripts.liveness_identity import extract, guard, unpack_node, unpack_pod

NODE = "test-node"


def node():
    return {
        "metadata": {"name": NODE, "uid": "n1"},
        "status": {
            "nodeInfo": {"kubeletVersion": "v1.36.4", "bootID": "boot1"},
            "conditions": [{"type": "Ready", "status": "True"}],
        },
    }


def pod(app, name, kind, port, period):
    probe = {kind: {"port": port}, "periodSeconds": period, "timeoutSeconds": 1}
    return {
        "metadata": {
            "labels": {"app": app},
            "name": f"{app}-example",
            "namespace": "boutique",
            "uid": f"{app}-uid",
        },
        "spec": {
            "nodeName": NODE,
            "containers": [{"name": name, "livenessProbe": probe}],
        },
        "status": {
            "phase": "Running",
            "containerStatuses": [
                {
                    "name": name,
                    "state": {"running": {"startedAt": "2026-01-01T00:00:00Z"}},
                    "ready": True,
                    "containerID": f"test://{app}",
                    "imageID": f"{app}-image",
                    "restartCount": 0,
                }
            ],
        },
    }


def cart():
    return pod("cartservice", "server", "grpc", 7070, 10)


def redis():
    return pod("redis-cart", "redis", "tcpSocket", 6379, 5)


def reading():
    return extract([node()], [cart(), redis()], NODE, 100.5)


def rejected(checks):
    return {key for key, ok in checks.items() if not ok}


def test_identity_ignores_list_order_and_unrelated_metadata():
    n, c, r = node(), cart(), redis()
    n["status"]["conditions"].insert(0, {"type": "MemoryPressure", "status": "False"})
    c["metadata"]["labels"]["tracking"] = "extra"
    r["metadata"]["resourceVersion"] = "2"
    actual = extract([n], [r, c], NODE, 100.5)
    assert not rejected(actual.tests)
    assert actual == reading()
    assert actual.identity["cart.cid"] == "test://cartservice"
    assert actual.identity["redis.cid"] == "test://redis-cart"
    assert actual.identity["node.boot"] == "boot1"


@pytest.mark.parametrize("size", [0, 2])
def test_cardinality_mismatch_does_not_select_a_node_or_pod(size):
    assert unpack_node([node()] * size, NODE) == ({"single_node": False}, {})
    assert unpack_pod([cart()] * size, NODE, "cart") == ({"single_pod": False}, {})


@pytest.mark.parametrize("conditions", [[], ["False"], ["Unknown"], ["True", "True"]])
def test_require_one_positive_node_ready_condition(conditions):
    n = node()
    n["status"]["conditions"] = [{"type": "Ready", "status": s} for s in conditions]
    checks, details = unpack_node([n], NODE)
    assert rejected(checks) == {"ready"}
    assert details == {"uid": "n1", "boot": "boot1"}


def test_wrong_node_and_version_are_separate_checks():
    n = node()
    n["status"]["nodeInfo"]["kubeletVersion"] = "v1.36.3"
    checks, _ = unpack_node([n], "other-node")
    assert rejected(checks) == {"name", "version"}


def test_missing_or_duplicated_route_cannot_borrow_a_sibling_identity():
    missing = extract([node()], [redis()], NODE, 100.5)
    assert rejected(missing.tests) == {"targets", "cart.single_pod"}
    assert "cart.uid" not in missing.identity
    duplicate = extract([node()], [cart(), cart()], NODE, 100.5)
    assert rejected(duplicate.tests) == {"cart.single_pod", "redis.single_pod"}
    assert set(duplicate.identity) == {"node.uid", "node.boot"}


def test_swapping_app_labels_fails_both_probe_contracts():
    c, r = cart(), redis()
    c["metadata"]["labels"], r["metadata"]["labels"] = (
        r["metadata"]["labels"],
        c["metadata"]["labels"],
    )
    sample = extract([node()], [c, r], NODE, 100.5)
    assert rejected(sample.tests) == {
        f"{route}.{key}"
        for route in ("cart", "redis")
        for key in ("name", "period", "port")
    }


def test_temporary_unready_is_not_an_identity_change_or_erased_by_recovery():
    first, c = reading(), cart()
    c["status"]["containerStatuses"][0]["ready"] = False
    transient = extract([node()], [c, redis()], NODE, 100.5)
    assert transient.identity == first.identity
    assert guard(first, transient, reading(), 120) == ["before.cart.ready"]
    assert guard(first, reading(), transient, 120) == ["after.cart.ready"]


def test_no_running_instance_or_container_id():
    r = redis()
    s = r["status"]["containerStatuses"][0]
    s["state"] = {"waiting": {}}
    del s["containerID"]
    checks, details = unpack_pod([r], NODE, "redis")
    assert rejected(checks) == {"id_set", "started_at"}
    assert details["cid"] is None and details["launch"] is None


@pytest.mark.parametrize("count", [0, 2])
def test_ambiguous_container_status_has_no_identity(count):
    c = cart()
    c["status"]["containerStatuses"] *= count
    checks, details = unpack_pod([c], NODE, "cart")
    assert rejected(checks) == {"single_container"}
    assert details == {}


def test_replacement_keeps_pod_name_but_changes_each_instance_field():
    r = redis()
    r["status"]["containerStatuses"][0].update(
        containerID="test://replacement",
        imageID="next-image",
        restartCount=1,
        state={"running": {"startedAt": "2026-01-01T00:01:00Z"}},
    )
    changed = extract([node()], [cart(), r], NODE, 100.5)
    assert not rejected(changed.tests)
    assert set(guard(reading(), changed, changed, 120)) == {
        "since.redis.cid",
        "since.redis.image",
        "since.redis.launch",
        "since.redis.restarts",
    }


def test_same_names_do_not_mask_recreated_pod_or_node_reboot():
    n, c = node(), cart()
    n["status"]["nodeInfo"]["bootID"] = "boot2"
    c["metadata"]["uid"] = "another-uid"
    changed = extract([n], [c, redis()], NODE, 100.5)
    assert set(guard(reading(), reading(), changed, 120)) == {
        "within.cart.uid",
        "within.node.boot",
    }


def test_deleted_unrelated_target_is_not_eligible():
    c = cart()
    c["spec"]["nodeName"] = "other-node"
    c["status"]["phase"] = "Pending"
    c["metadata"].update(
        namespace="elsewhere", deletionTimestamp="2026-01-01T00:01:00Z"
    )
    checks, _ = unpack_pod([c], NODE, "cart")
    assert rejected(checks) == {"node", "namespace", "running", "active"}


def test_wrong_endpoint_period_and_timeout_are_independently_reported():
    r = redis()
    r["spec"]["containers"][0]["livenessProbe"] = {
        "tcpSocket": {"port": 6380, "host": "different-host"},
        "periodSeconds": 10,
        "timeoutSeconds": 2,
    }
    checks, _ = unpack_pod([r], NODE, "redis")
    assert rejected(checks) == {"port", "pod_host", "period", "timeout"}


def test_correct_port_but_wrong_probe_protocol():
    c = cart()
    probe = c["spec"]["containers"][0]["livenessProbe"]
    probe["tcpSocket"] = probe.pop("grpc")
    checks, _ = unpack_pod([c], NODE, "cart")
    assert rejected(checks) == {"port"}


def test_nonfinite_process_marker_stops_extraction():
    with pytest.raises(ValueError, match="nonfinite start"):
        extract([node()], [cart(), redis()], NODE, float("nan"))
