"""R176 offline identities and counters for the two clients and two backends."""

import pytest

from scripts import crossed_rpc_counts as c

NS = "sop-copy-12340000cafe"


def scene(low="X"):
    pods = {}
    lines = []
    expected = {}
    for idx, role in enumerate("ABXY", 1):
        uid = f"fedcba98-1234-5678-abcd-00000000000{idx}"
        name = "rpc-" + role.lower()
        names = ["client"] if role in "AB" else ["server", "relay"]
        limits = [1000] if role in "AB" else [20 if role == low else 200, 1000]
        parent = c.PREFIX + uid.replace("-", "_") + ".slice"
        expected[role] = {"parent": ["/sys/fs/cgroup" + parent, sum(limits)]}
        declared = []
        live = []
        for j, (key, limit) in enumerate(zip(names, limits, strict=True)):
            token = str(2 * idx + j) * 64
            leaf = parent + "/cri-containerd-" + token + ".scope"
            expected[role][key] = ["/sys/fs/cgroup" + leaf, limit]
            cpu = "1" if limit == 1000 and role in "AX" else f"{limit}m"
            declared.append({"name": key, "resources": {"limits": {"cpu": cpu}}})
            live.append(
                {
                    "name": key,
                    "containerID": "containerd://" + token,
                    "ready": True,
                    "restartCount": 0,
                    "resources": {"limits": {"cpu": f"{limit}m"}},
                }
            )
            labels = f'container="{key}",id="{leaf}",namespace="{NS}",pod="{name}"'
            for metric in (c.metrics.PERIODS, c.metrics.THROTTLED, c.metrics.USAGE):
                lines.append(f"{metric}{{{labels}}} 7 1730000000000")
        pods[role] = {
            "metadata": {
                "uid": uid,
                "name": name,
                "namespace": NS,
                "labels": {**c.incident_copy.labels(NS), "route": role},
            },
            "spec": {"nodeName": c.ctrl.NODE, "containers": declared},
            "status": {
                "phase": "Running",
                "hostIP": "node",
                "containerStatuses": live[::-1],
            },
        }
    return pods, "\n".join(lines), expected


@pytest.mark.parametrize("low", ["X", "Y", None])
def test_all_six_leaves_and_four_parents(low):
    pods, page, expected = scene(low)
    assert c.groups(NS, pods, page + "\n" + page.replace(NS, "other")) == expected
    assert expected["B"]["parent"][1] == 1000
    for role in "XY":
        assert expected[role]["parent"][1] == (1020 if low == role else 1200)


@pytest.mark.parametrize(
    "field",
    [
        "wrong_route",
        "bad_uid",
        "duplicate_uid",
        "duplicate_instance",
        "foreign",
        "low_relay",
        "drift",
        "missing_relay",
        "restarted",
        "different_node",
        "host",
        "terminating",
        "extra_container",
        "unready",
    ],
)
def test_changed_inventory_fails(field):
    pods, page, _ = scene()
    p = pods["X"]
    md, spec, status = p["metadata"], p["spec"], p["status"]
    relay = status["containerStatuses"][0]
    if field == "wrong_route":
        md["labels"]["route"] = "Y"
    elif field == "bad_uid":
        md["uid"] = "../"
    elif field == "duplicate_uid":
        md["uid"] = pods["A"]["metadata"]["uid"]
    elif field == "duplicate_instance":
        relay["containerID"] = pods["A"]["status"]["containerStatuses"][0][
            "containerID"
        ]
    elif field == "foreign":
        md["namespace"] = "other"
    elif field == "low_relay":
        spec["containers"][1]["resources"]["limits"]["cpu"] = "20m"
    elif field == "drift":
        status["containerStatuses"][1]["resources"]["limits"]["cpu"] = "200m"
    elif field == "missing_relay":
        status["containerStatuses"].pop(0)
    elif field == "restarted":
        relay["restartCount"] = 1
    elif field == "different_node":
        spec["nodeName"] = "other"
    elif field == "host":
        status["hostIP"] = "other"
    elif field == "terminating":
        md["deletionTimestamp"] = "now"
    elif field == "extra_container":
        spec["containers"].append(spec["containers"][1])
    elif field == "unready":
        relay["ready"] = False
    with pytest.raises(ValueError):
        c.groups(NS, pods, page)


def test_never_copy_a_path_from_the_metric_label():
    pods, page, expected = scene()
    leaf = expected["Y"]["relay"][0].removeprefix("/sys/fs/cgroup")
    for bad in (
        page.replace(leaf, "/other" + leaf),
        page.replace(leaf, leaf[:-8] + "00.scope"),
        "\n".join(line for line in page.splitlines() if leaf not in line),
        page + "\n" + page.splitlines()[-2].replace('pod="rpc-y"', 'pod="extra"'),
        page.replace(NS, "boutique"),
    ):
        with pytest.raises(ValueError):
            c.groups(NS, pods, bad)


@pytest.mark.parametrize("quota", [20, 200, 1000, 1020, 1200])
def test_counter_fields(quota):
    raw = f"{quota * 100} 100000\nusage_usec 18\nuser_usec 10\nnr_periods 5\nnr_throttled 1\nthrottled_usec 9\n"
    assert c.counters(raw, quota) == [quota * 100, 100000, 1, 5, 18, 9]
    for bad in (
        raw.replace(" 100000", " 99999"),
        raw.replace(" 1\n", " 9\n"),
        raw.split("throttled_usec")[0],
        raw + "nr_periods 101\n",
        raw.replace(" 9\n", " -1\n"),
        raw.replace(" 18\n", f" {2**53}\n"),
    ):
        with pytest.raises(ValueError):
            c.counters(bad, quota)
    for invalid in (float(quota), True, "20m", 0, 1000 if quota != 1000 else 20):
        with pytest.raises(ValueError):
            c.counters(raw, invalid)


def probe_page(pods):
    def result(role, kind, count, status="successful"):
        md = pods[role]["metadata"]
        tags = f'container="server",namespace="{NS}",pod="{md["name"]}",pod_uid="{md["uid"]}",probe_type="{kind}",result="{status}"'
        return f"prober_probe_total{{{tags}}} {count}"

    x = result("X", "Liveness", 11)
    return "\n".join(
        [
            "process_start_time_seconds 1.234e+09",
            result("X", "Startup", 1),
            result("X", "Readiness", 7),
            result("X", "Readiness", 2, "failed"),
            result("Y", "Readiness", 5),
            result("Y", "Liveness", 3),
            result("Y", "Liveness", 1, "unknown"),
            x.replace(NS, "other"),
            x.replace('container="server"', 'container="relay"'),
            x,
        ]
    )


def test_probe_separation():
    pods, _, _ = scene()
    assert c.health(NS, pods, probe_page(pods)) == {
        "epoch": "1.234e+09",
        "X": {"Liveness": [11, 0, 0], "Readiness": [7, 2, 0]},
        "Y": {"Liveness": [3, 0, 1], "Readiness": [5, 0, 0]},
    }


@pytest.mark.parametrize("reader", [c.groups, c.health])
def test_disposable_node_must_match_the_entire_inventory(reader):
    pods, metrics, _ = scene()
    page = metrics if reader is c.groups else probe_page(pods)
    expected = reader(NS, pods, page)
    node = "sop-rpc-0123456789ab-control-plane"
    for pod in pods.values():
        pod["spec"]["nodeName"] = node
    assert reader(NS, pods, page, node=node) == expected
    with pytest.raises(ValueError):
        reader(NS, pods, page)
    for pod in pods.values():
        pod["spec"]["nodeName"] = "sop-rpc-abcdef012345-control-plane"
        with pytest.raises(ValueError):
            reader(NS, pods, page, node=node)
        pod["spec"]["nodeName"] = node
    for pod in pods.values():
        pod["spec"]["nodeName"] = "foreign"
    with pytest.raises(ValueError):
        reader(NS, pods, page, node="foreign")


def test_probe_rejects_stale_or_malformed_data():
    pods, _, _ = scene()
    page = probe_page(pods)
    for bad in (
        page.replace(pods["Y"]["metadata"]["uid"], "stale"),
        page.replace(" 11", " 11.5"),
        page.replace("1.234e+09", "-1"),
        page.replace("unknown", "other"),
        page + "\n" + page.splitlines()[-1],
        page + "\n" + page.splitlines()[0],
        page.rsplit("\n", 1)[0],
        page.partition("\n")[2],
    ):
        with pytest.raises(ValueError):
            c.health(NS, pods, bad)
