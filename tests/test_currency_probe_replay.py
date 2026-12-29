"""R173. Recompute the complete paired panel, reject broken provenance."""

from copy import deepcopy

import pytest

from scripts import currency_probe_replay as replay

SEC = 10**9


def readings(side, n):
    return {
        "uid": side,
        "pod": replay.pair.PODS[side],
        "namespace": "copy",
        "container": "server",
        "epoch": "1",
        "count": n,
        "le": n,
        "le25": n,
        "inf": n,
        "success": n,
        "failed": None,
        "unknown": None,
        "total": n * 0.001,
    }


def panel(batch=1):
    rows = []
    for i, code in enumerate(replay.ORDER, 1):
        origin = (i - 1) * 110 * SEC
        raw = {
            k: origin + v * SEC
            for k, v in {"stable": 0, "launch": 25, "done": 89, "end": 103}.items()
        }
        for name, offset, n in [("first", 20, i - 1), ("last", 100, i)]:
            raw[name] = {
                k: [
                    origin + (offset + j) * SEC,
                    origin + (offset + j) * SEC + 5,
                    0,
                    n * 100,
                    n * 500,
                ]
                for j, k in enumerate("AB")
            }
        data = []
        for k in "AB":
            data.append([k, 0, 1, 1, 0, True])
            data.extend(
                [k, s, j, 4_000_000, 100_000, True]
                for s in range(1, 31)
                for j in range(9)
            )
        item = {
            "cpu": raw,
            "quotas": {k: replay.cpu.levels(batch, k) for k in "AB"},
            "stage": i,
            "delay": None if code == "-" else code,
            "traffic": data,
            "queue": None if code == "-" else {"packets": 33, "drops": 0},
        }
        for name, t, n in [("before", 24, i - 1), ("after", 99, i)]:
            item[name] = {
                "start": origin + t * SEC,
                "end": origin + t * SEC + 5,
                "values": {k: readings(k, n * 7) for k in "AB"},
            }
        rows.append(item)
    return rows


def test_replay():
    src = panel()
    raw = deepcopy(src)
    out = replay.replay(1, src)
    assert raw == src
    assert out["stop"] and not out["excluded"]
    assert out["windows"][0]["B"]["quota_m"] == 25
    assert replay.replay(2, panel(2))["windows"][0]["A"]["quota_m"] == 25
    with pytest.raises(ValueError):
        replay.replay(2, src)
    src[2]["traffic"][4][-1] = False
    assert replay.replay(1, src)["excluded"][0]["stage"] == 3
    for item in src[3:]:
        item["after"]["values"]["B"]["failed"] = 1
    src[4]["before"]["values"]["B"]["failed"] = 1
    out = replay.replay(1, src)
    assert out["windows"][3]["B"]["probe"]["n"] == 7
    assert out["excluded"][-1]["B"] == ["probe_failures"]


@pytest.mark.parametrize(
    "field",
    (
        "order",
        "queue",
        "cpu",
        "uid",
        "bucket",
        "envelope",
        "unbound",
        "dispatch",
        "backwards",
    ),
)
def test_malformed(field):
    src = panel()
    r = src[1]
    if field == "order":
        r["delay"] = "B"
    if field == "queue":
        r["queue"]["drops"] = 1
    if field == "cpu":
        r["cpu"]["last"]["A"][2] = 101
    if field == "uid":
        r["before"]["values"]["B"]["uid"] = "A"
    if field == "bucket":
        r["after"]["values"]["B"]["le25"] = 5
    if field == "envelope":
        r["cpu"]["last"]["B"][0] = r["after"]["start"]
    if field == "unbound":
        r["traffic"][-1][3] = 30 * SEC
    if field == "dispatch":
        r["cpu"]["launch"] = r["before"]["start"]
    if field == "backwards":
        r["cpu"]["first"]["A"][3] = 0
    with pytest.raises(ValueError):
        replay.replay(1, src)
