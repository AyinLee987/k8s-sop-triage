"""Offline destination checks for the two R147 workloads."""

from copy import deepcopy

import pytest

from experiments.business import slow_control as control

NS = "sop-copy-001122334455"


def replica(side):
    if side == "C":
        name, app, container, ip = "cart-live", "cartservice", "server", "10.244.0.42"
    else:
        name, app, container, ip = "redis-live", "redis-cart", "redis", "10.244.0.43"
    return {
        "metadata": {
            "namespace": NS,
            "name": name,
            "uid": f"uid-{side}",
            "labels": {**control.incident_copy.labels(NS), "app": app},
        },
        "spec": {"nodeName": control.NODE, "containers": [{"name": container}]},
        "status": {
            "phase": "Running",
            "podIP": ip,
            "podIPs": [{"ip": ip}],
            "conditions": [{"type": "Ready", "status": "True"}],
            "containerStatuses": [
                {"name": container, "ready": True, "restartCount": 0}
            ],
        },
    }


@pytest.mark.parametrize(
    ("side", "address"), [("C", "10.244.0.42"), ("R", "10.244.0.43")]
)
def test_only_selected_arm_can_supply_the_destination(side, address):
    pod = replica(side)
    uid = pod["metadata"]["uid"]
    listing = [replica("C"), replica("R")]
    assert control.cart_destination(NS, pod, iter(listing), uid, side) == address
    with pytest.raises(ValueError):
        control.cart_destination(NS, pod, listing, uid, "R" if side == "C" else "C")
    with pytest.raises(ValueError):
        control.cart_destination(NS, pod, listing, "stale", side)
    with pytest.raises(ValueError):
        control.destination(NS, pod, listing, uid)


@pytest.mark.parametrize("side", ["", "c", "r", "CR", "cartservice", None, []])
def test_no_implicit_arm(side):
    pod = replica("C")
    with pytest.raises(ValueError):
        control.cart_destination(NS, pod, [pod], "uid-C", side)


@pytest.mark.parametrize(
    ("path", "bad"),
    [
        (("metadata", "namespace"), "boutique"),
        (("metadata", "name"), "cart-live-old"),
        (("metadata", "labels", "app"), "redis-cart"),
        (("metadata", "labels", "instance"), "other"),
        (("metadata", "labels", "study"), "other"),
        (("metadata", "deletionTimestamp"), "2026-12-29T10:00:00Z"),
        (("spec", "nodeName"), "foreign"),
        (("spec", "hostNetwork"), True),
        (("spec", "containers", 0, "name"), "redis"),
        (("spec", "containers"), [{"name": "server"}, {"name": "sidecar"}]),
        (("status", "phase"), "Pending"),
        (("status", "podIP"), "10.244.1.42"),
        (("status", "conditions", 0, "status"), "False"),
        (("status", "containerStatuses"), []),
        (("status", "containerStatuses", 0, "name"), "redis"),
        (("status", "containerStatuses", 0, "ready"), False),
        (("status", "containerStatuses", 0, "ready"), "false"),
        (("status", "containerStatuses", 0, "restartCount"), 1),
        (("status", "containerStatuses", 0, "restartCount"), False),
        (("status", "containerStatuses", 0, "restartCount"), None),
    ],
)
def test_unverified_destination_is_rejected(path, bad):
    pod = replica("C")
    owner = pod
    for key in path[:-1]:
        owner = owner[key]
    owner[path[-1]] = bad
    with pytest.raises(ValueError):
        control.cart_destination(NS, pod, [pod], "uid-C", "C")


def test_missing_restart_count_cannot_certify_a_fresh_container():
    pod = replica("R")
    del pod["status"]["containerStatuses"][0]["restartCount"]
    with pytest.raises(ValueError):
        control.cart_destination(NS, pod, [pod], "uid-R", "R")


def test_inventory_requires_a_unique_ip_and_uid_across_namespaces():
    pod = replica("R")
    other = replica("C")
    other["metadata"]["namespace"] = "boutique"
    same_ip = deepcopy(other)
    same_ip["status"]["podIP"] = pod["status"]["podIP"]
    secondary = deepcopy(other)
    secondary["status"]["podIPs"].append({"ip": pod["status"]["podIP"]})
    same_uid = deepcopy(other)
    same_uid["metadata"]["uid"] = "uid-R"
    for listed in (
        [other],
        [pod, pod],
        [pod, same_ip],
        [pod, secondary],
        [pod, same_uid],
    ):
        with pytest.raises(ValueError):
            control.cart_destination(NS, pod, listed, "uid-R", "R")
