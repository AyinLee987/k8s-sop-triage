import json
from copy import deepcopy

import pytest

from scripts import checkout_probe_replay as trial

MS = 1_000_000


def orders(stage, code):
    rows = []
    times = []
    for j in range(2 if not stage else 26):
        lane = trial.client.direction(stage, j)
        slow = lane == "B" or code != "-"
        span = (200 if slow else 10) * MS
        rows.append([j, lane, 0, MS, span + 10 * MS, True])
        start = (100_000 * stage + 2600 * j) * MS
        times.append([start, start + span, start + span + MS])
    return {"payload": [stage, [MS] * 3, rows], "markers": times}


@pytest.fixture
def data():
    values = {
        side: {
            "namespace": "copy",
            "pod": trial.PODS[side],
            "container": "server",
            "uid": side,
            "epoch": "1",
            "success": 0,
            "failed": None,
            "unknown": None,
            "le": 0,
            "inf": 0,
            "count": 0,
            "total": 0.0,
        }
        for side in trial.SIDES
    }

    def sample(at):
        return {"at": at, "took": 0.08, "values": deepcopy(values)}

    rows = []
    for i, code in enumerate(trial.choice.ORDER, 1):
        at = (i - 1) * 100
        initial = sample(at)
        target = "A" if code == "D" else code
        for side, v in values.items():
            for key in ("success", "inf", "count"):
                v[key] += 7
            if side != target:
                v["le"] += 7
            v["total"] += 1.4 if side == target else 0.07
        rows.append(
            {
                "stage": i,
                "delay": code if code != "-" else None,
                "completed": True,
                "before": initial,
                "after": sample(at + 75),
                "queue": {} if code != "-" else None,
                **orders(i, code),
            }
        )
    return {"check": orders(0, "-"), "windows": rows}


def test_serial_controls_are_not_additive(data):
    rows, clients, s = trial.replay(data)
    assert rows[1]["B"]["five"] is None
    assert rows[1]["A"]["five"] == "D"
    assert rows[2]["A"]["four"] is None
    assert s["passed"] and s["cart_added"] == 4
    assert s["probe_count"] == 6 * 13 * 7 and s["probe_slow"] == 10 * 7
    assert sum(c["attempts"] for c in clients) == 312


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["windows"].pop(),
        lambda d: d["check"]["markers"][0].__setitem__(0, 1),
        lambda d: d["windows"][0]["payload"][2][3].__setitem__(2, 101 * MS),
        lambda d: d["windows"][1]["payload"][2][4].__setitem__(5, False),
        lambda d: d["windows"][2]["before"].update(at=193),
        lambda d: d["windows"][0]["after"].update(at=52),
        lambda d: d["windows"][1]["after"]["values"]["X"].update(epoch="2"),
        lambda d: d["windows"][1]["after"]["values"]["B"].update(pod=trial.PODS["A"]),
        lambda d: d["windows"][1]["queue"].update(drops=True),
        lambda d: d["windows"][0].update(completed=False),
        lambda d: d["windows"][2]["markers"][0].__setitem__(0, 0),
        lambda d: d["windows"][1]["markers"][1].__setitem__(1, 150_000 * MS),
        lambda d: d["windows"][4]["before"]["values"]["P"].update(success=999),
        lambda d: d["windows"][2]["after"]["values"]["Q"].update(failed=1),
        lambda d: d["windows"][1].update(delay="P"),
    ],
)
def test_incomplete_or_inconsistent_not_scored(data, change):
    change(data)
    with pytest.raises(ValueError):
        trial.replay(data)


def test_failed_contrast_is_not_an_invalid_record(data, monkeypatch, tmp_path):
    path = tmp_path / "export"
    monkeypatch.setattr(trial, "SOURCE", path)
    path.write_text(json.dumps(data))
    assert trial.main() == 0
    data["windows"][0].update(orders(1, "X"))
    path.write_text(json.dumps(data))
    assert trial.main() == 1
    data["windows"][0]["completed"] = False
    path.write_text(json.dumps(data))
    assert trial.main() == 2
