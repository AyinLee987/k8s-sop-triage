"""Synthetic chronological controls for receiver probes. No private data."""

from copy import deepcopy

import pytest

from scripts import checkout_receiver_replay as sim

MS = 1_000_000


def calls(stage, code):
    records = []
    marks = []
    clocks = []
    for j in range(26 if stage else 2):
        lane = sim.client.direction(stage, j)
        slow = lane == "B" or code in ("L", "D", "T")
        delay = MS * (200 if slow else 10)
        total = delay + 10 * MS
        at = (100_000 * stage + 2_600 * j) * MS
        records.append([j, lane, 0, MS, total, True])
        marks.append([at, at + delay, at + delay + MS])
        clocks.append([0, at, at, at + total, at + total, 0])
    return {"payload": [stage, [MS] * 3, records], "markers": marks, "clocks": clocks}


@pytest.fixture()
def source():
    values = {
        k: {
            "uid": k,
            "pod": sim.PODS[k],
            "epoch": "1",
            "namespace": "copy",
            "container": "server",
            "le25": 0,
            "count": 0,
            "inf": 0,
            "le": 0,
            "total": 0.0,
            "failed": None,
            "unknown": None,
            "success": 0,
        }
        for k in sim.WATCH
    }

    def sample(t):
        return {"values": deepcopy(values), "at": t, "took": 0.1}

    windows = []
    for i, code in enumerate(sim.choice.ORDER, 1):
        target = "A" if code == "D" else code
        t = (i - 1) * 100
        first = sample(t)
        for k, s in values.items():
            ms = 10 if k != target else (65 if k in "LM" else 350)
            for field in ("count", "success", "inf"):
                s[field] += 7
            s["le25"] += 7 * int(ms <= 25)
            s["le"] += 7 * int(ms <= 100)
            s["total"] += 7 * ms / 1000
        windows.append(
            {
                "stage": i,
                "delay": None if code == "-" else code,
                "before": first,
                "after": sample(t + 75),
                "completed": True,
                "queue": None if code == "-" else {"packets": 100, "drops": 0},
                **calls(i, code),
            }
        )
    return {"check": calls(0, None), "windows": windows}


def test_blind_judgment_before_scoring(source):
    old = deepcopy(source)
    rows, views, scores = sim.replay(source)
    assert source == old and scores["passed"]
    assert [scores[p]["correct"] for p in sim.choice.POLICIES] == [6, 6, 6, 10]
    assert (
        rows[1]["A"]["six_25"]["choice"] == "L"
        and rows[1]["B"]["six_25"]["choice"] is None
    )
    assert (
        rows[2]["B"]["six_25"]["choice"] == "L"
        and rows[2]["A"]["six_25"]["choice"] is None
    )
    assert views[1]["A"]["whole_ms"] == 210


def test_only_full_schedule_can_pass(source):
    source["windows"] = source["windows"][:2]
    with pytest.raises(ValueError):
        sim.replay(source)
    assert sim.replay(source, partial=True)[2] is None


@pytest.mark.parametrize(
    "fault",
    [
        lambda item: item["before"]["values"]["M"].update(uid="L"),
        lambda item: item["before"]["values"]["T"].update(epoch="2"),
        lambda item: item["after"]["values"]["L"].update(le25=99),
        lambda item: item["after"]["values"].pop("L"),
        lambda item: item.update(completed=False),
        lambda item: item["after"].update(at=item["before"]["at"] + 1),
        lambda item: item["after"].update(at=item["before"]["at"] + 70),
        lambda item: item["queue"].update(drops=1),
        lambda item: item.update(delay="M"),
        lambda item: item["queue"].update(packets=0),
        lambda item: item["clocks"][4].__setitem__(3, 1),
        lambda item: item["payload"][2][-1].__setitem__(5, False),
    ],
)
def test_wrong_side_scope_or_clock_stops_evaluation(source, fault):
    fault(source["windows"][1])
    with pytest.raises(ValueError):
        sim.replay(source)
