"""Cross-check identities, windows, counter bounds and clock jumps using synthetic data."""

from copy import deepcopy

import pytest

from scripts import checkout_resource_direct as c

NS = "sop-copy-" + "a" * 12
MS = 1_000_000
S = 1000 * MS


def sample(idx=0):
    objects = {}
    lines = []
    t = 1730000000000 + idx * 90000
    for i, k in enumerate(c.WATCH, 1):
        uid = f"12345678-abcd-abcd-1234-{i:012d}"
        token = f"{i:064d}"
        name = c.PODS[k]
        objects[k] = {
            "metadata": {"namespace": NS, "name": name, "uid": uid},
            "status": {
                "hostIP": "host",
                "containerStatuses": [
                    {
                        "name": "server",
                        "containerID": "containerd://" + token,
                        "restartCount": 0,
                        "ready": True,
                    }
                ],
            },
            "spec": {
                "containers": [
                    {
                        "name": "server",
                        "resources": {
                            "limits": {"cpu": str(c.resource.QUOTAS[k]) + "m"}
                        },
                    }
                ]
            },
        }
        group = (
            c.PREFIX
            + uid.replace("-", "_")
            + ".slice/cri-containerd-"
            + token
            + ".scope"
        )
        for metric, count in [
            (c.resource.metrics.PERIODS, 101 + idx * 62),
            (c.resource.metrics.THROTTLED, i + idx),
        ]:
            labels = f'container="server",id="{group}",namespace="{NS}",pod="{name}"'
            lines.append(f"{metric}{{{labels}}} {count} {t}")
    return c.resource.scoped(NS, objects, "\n".join(lines))


def counter(k, i):
    return (
        f"{c.resource.QUOTAS[k] * 100} 100000\nusage_usec {i + 1000}\nuser_usec 77\n"
        f"nr_periods {100 + i * 50}\nnr_throttled {i}\ncore_sched.force_idle_usec 0\n"
    )


@pytest.fixture
def run():
    window = {
        "stage": 1,
        **{k: i * S for k, i in zip(c.TIMES, [0, 24, 96, 99, 100, 120], strict=True)},
    }
    raw = {"stage": 1, "start": sample(0), "stop": sample(1), "source": {}}
    for i, field in enumerate(["first", "last"]):
        raw["source"][field] = {}
        window[field] = {}
        for pos, k in enumerate(c.WATCH):
            t = (21 + 80 * i) * S + pos * 100 * MS
            raw["source"][field][k] = counter(k, i)
            window[field][k] = [t, t + 50 * MS, *c.parse(k, counter(k, i))]
    page = {
        "values": {
            k: {"pod": row["name"], "uid": row["uid"], "namespace": NS}
            for k, row in zip(c.WATCH, raw["start"][0], strict=True)
        }
    }
    return {"before": page, "after": deepcopy(page), "stage": 1}, raw, window


def test_validated_bracket(run):
    out = c.verify(NS, *run)
    assert len(out) == 8 and out["T"]["quota_m"] == 300
    assert out["L"]["hits"] == 1 and out["L"]["periods"] == 50
    assert out["A"]["span_ns"] == [80 * S - 50 * MS, 80 * S + 50 * MS]
    paths = c.paths(NS, run[1]["start"])
    assert all(
        pair[0].endswith("/cpu.max") and pair[1].endswith("/cpu.stat")
        for pair in paths.values()
    )


@pytest.mark.parametrize(
    "mutate",
    [
        lambda x: x[1]["start"][0][0].update(uid="invalid"),
        lambda x: x[1]["source"]["first"].update(T=counter("L", 0)),
        lambda x: x[1]["source"]["last"].update(M=counter("M", 0)),
        lambda x: x[2].update(launch=21 * S),
        lambda x: x[2].update(removed=102 * S),
        lambda x: x[2].update(succeeded=99 * S),
        lambda x: x[2]["last"]["A"].__setitem__(2, 51),
        lambda x: x[2]["last"]["A"].__setitem__(3, 100),
        lambda x: x[2]["last"]["A"].__setitem__(4, 998),
        lambda x: x[2]["first"]["A"].__setitem__(1, 26 * S),
        lambda x: x[0]["before"]["values"]["B"].update(uid="other"),
    ],
)
def test_ambiguous_or_noncovering_intervals(run, mutate):
    mutate(run)
    with pytest.raises(ValueError):
        c.verify(NS, *run)


def test_misaligned_but_locally_valid_dates_are_not_eligible():
    ticks = [[0, i * S, i * S, i * S + MS, i * S + MS, 0] for i in range(26)]
    case = {"clocks": ticks}
    assert c.resource.bounds(case) == (2 * S, 25 * S + MS)
    for t in ticks[10:]:
        t[1] -= 200 * MS
        t[4] -= 200 * MS
    assert c.resource.drift(case) == 200 * MS
    with pytest.raises(ValueError):
        c.resource.bounds(case)
