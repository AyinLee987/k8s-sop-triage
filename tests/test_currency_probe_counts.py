"""Offline identity and quota checks on hand-built R173 observations."""

import json

import pytest

from scripts import currency_probe_counts as c

NS = "sop-copy-123abc456def"


def sample(batch=1):
    pods = {}
    lines = []
    roots = {}
    for i, side in enumerate("AB", 1):
        uid = f"11111111-aaaa-bbbb-cccc-{i:012}"
        token = str(i) * 64
        name = f"currency-{side.lower()}"
        quota = 200 if batch == i else 25
        server = {"name": "server", "resources": {"limits": {"cpu": f"{quota}m"}}}
        status = {
            "name": "server",
            "ready": True,
            "restartCount": 0,
            "containerID": "containerd://" + token,
        }
        pods[side] = {
            "metadata": {"name": name, "uid": uid, "namespace": NS},
            "spec": {"containers": [server]},
            "status": {"hostIP": "node", "containerStatuses": [status]},
        }
        group = (
            "/kubelet.slice/kubelet-kubepods.slice/kubelet-kubepods-burstable.slice/"
            f"kubelet-kubepods-burstable-pod{uid.replace('-', '_')}.slice/"
            f"cri-containerd-{token}.scope"
        )
        roots[side] = "/sys/fs/cgroup" + group
        for metric in (c.metrics.PERIODS, c.metrics.THROTTLED, c.metrics.USAGE):
            tags = f'container="server",id="{group}",namespace="{NS}",pod="{name}"'
            lines.append(f"{metric}{{{tags}}} 22 1730000000000")
    return pods, "\n".join(lines), roots


@pytest.mark.parametrize("batch", [1, 2])
def test_paths_from_roundtripped_inventory(batch):
    pods, page, roots = sample(batch)
    extra = (
        page.replace(NS, "sop-copy-111122223333") + '\nother{namespace="' + NS + '"} 5'
    )
    snap = c.scoped(NS, batch, pods, page + "\n" + extra)
    assert snap[1] == {"node": page + "\n"}
    assert c.paths(NS, batch, json.loads(json.dumps(snap))) == {
        k: (r + "/cpu.max", r + "/cpu.stat") for k, r in roots.items()
    }
    with pytest.raises(ValueError):
        c.scoped(NS, 3 - batch, pods, page)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p["metadata"].update(namespace="default"),
        lambda p: p["metadata"].update(name="currency-b"),
        lambda p: p["metadata"].update(deletionTimestamp="now"),
        lambda p: p["status"].update(hostIP="other"),
        lambda p: p["spec"]["containers"].append({"name": "sidecar"}),
        lambda p: p["status"]["containerStatuses"][0].update(restartCount=1),
        lambda p: p["status"]["containerStatuses"][0].update(ready=False),
    ],
)
def test_inventory_rejects(mutate):
    pods, page, _ = sample()
    mutate(pods["A"])
    with pytest.raises(ValueError):
        c.scoped(NS, 1, pods, page)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p[0].reverse(),
        lambda p: p[0][0].update(uid="../bad"),
        lambda p: p[0][0].update(uid=p[0][1]["uid"]),
        lambda p: p[0][0].update(instances=p[0][1]["instances"]),
        lambda p: p[0][0].update(limited=[]),
        lambda p: p[0][0]["instances"][0].__setitem__(2, 1),
        lambda p: p[1].update(second=p[1]["node"]),
        lambda p: p[1].update(node=p[1]["node"].replace("pod11111111", "pod22222222")),
        lambda p: p[1].update(node=p[1]["node"].replace("cri-containerd-", "docker-")),
        lambda p: p[1].update(node=p[1]["node"].replace(c.metrics.PERIODS, "absent")),
        lambda p: p[1].update(node=p[1]["node"] + p[1]["node"]),
    ],
)
def test_snapshot_rechecked(mutate):
    pods, page, _ = sample()
    snap = c.scoped(NS, 1, pods, page)
    mutate(snap)
    with pytest.raises(ValueError):
        c.paths(NS, 1, snap)


STAT = "usage_usec 125\nnr_periods 9\nnr_throttled 2\ncore_sched.force_idle_usec 0\n"


@pytest.mark.parametrize(
    ("batch", "side", "quota"),
    [(1, "A", 20000), (1, "B", 3000), (2, "A", 3000), (2, "B", 20000)],
)
def test_stat(batch, side, quota):
    text = f"{quota} 100000\n" * 2 + STAT
    assert c.parse(batch, side, text) == [2, 9, 125]
    with pytest.raises(ValueError):
        c.parse(3 - batch, side, text)


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "max 100000\n" + STAT,
        "20000 99999\n" + STAT,
        "20000 100000\n" * 2,
        "20000 100000\n" * 2 + STAT + "usage_usec 2\n",
        "20000 100000\n" * 2 + STAT.replace("9", "1"),
        "20000 100000\n" * 2 + STAT.replace("125", "-1"),
        "20000 100000\n" * 2 + STAT.replace("125", str(2**53)),
    ],
)
def test_stat_incomplete_or_unsafe(bad):
    with pytest.raises(ValueError):
        c.parse(1, "A", bad)


@pytest.mark.parametrize(
    "pod,container", [(2500, 3000), (3000, 2500), (2500, 2500), (3000, 4000)]
)
def test_effective_quota_must_match_both_levels(pod, container):
    assert c.levels(1, "B") == [25, 3000, 3000, 100000]
    with pytest.raises(ValueError):
        c.parse(1, "B", f"{container} 100000\n{pod} 100000\n" + STAT)


@pytest.mark.parametrize("bad", [True, 1.0, 0, 3])
def test_batch_type(bad):
    pods, page, _ = sample()
    snap = c.scoped(NS, 1, pods, page)
    with pytest.raises(ValueError):
        c.paths(NS, bad, snap)
    with pytest.raises(ValueError):
        c.scoped(NS, bad, pods, page)
    with pytest.raises(ValueError):
        c.parse(bad, "A", "20000 100000\n" + STAT)
