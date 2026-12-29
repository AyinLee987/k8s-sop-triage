import json
from copy import deepcopy

import pytest

from scripts import checkout_clock_trial as dual_trial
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


@pytest.fixture
def dual(data):
    for item in [data["check"], *data["windows"]]:
        item["clocks"] = []
        for t, row in zip(item["markers"], item["payload"][2], strict=True):
            start, end = t[0], t[0] + row[4]
            item["clocks"].append([0, start, start, end, end, 0])
    return data


def test_dual_probes_count_physical_once_and_do_not_mutate(dual):
    original = deepcopy(dual)
    rows, calls, summary = dual_trial.replay(dual)
    assert dual == original
    assert summary["passed"] and summary["timed"] == 312
    assert summary["states"] == {"fast": 36, "slow": 276}
    assert summary["legacy_valid_stages"] == list(range(1, 14))
    assert summary["legacy_prefix_windows"] == 13
    assert summary["same_as_whole_rpc"] == 26 and not summary["reasons"]
    assert summary["probe_count"] == 6 * 13 * 7
    assert len(calls) == 13 and rows[1]["B"]["five"] is None
    assert rows[2]["A"]["four"] is None and rows[2]["A"]["five"] == "T"
    with pytest.raises(ValueError):
        trial.replay(dual)


@pytest.mark.parametrize("count", [1, 2, 3])
def test_clock_jumps_are_unknown_and_stay_in_the_denominator(dual, count):
    item = dual["windows"][1]
    for seq in range(3, 3 + 2 * count, 2):
        assert item["payload"][2][seq][1] == "A"
        item["clocks"][seq][4] -= 800 * MS
        item["markers"][seq][1] -= 800 * MS
        item["markers"][seq][2] -= 800 * MS
    rows, _, result = dual_trial.replay(dual)
    d = rows[1]["A"]
    assert (d["lower"], d["upper"], d["unknown"]) == (12 - count, 12, count)
    assert d["five"] == ("D" if count <= 2 else None)
    assert result["passed"] == (count <= 2)
    assert result["same_as_whole_rpc"] == (26 if count <= 2 else 25)
    assert result["timed"] == 312 and result["states"]["unknown"] == count
    assert result["reasons"] == {
        "clock_shift": count,
        "marker_order": count,
        "outside_wall": count,
    }
    assert 2 not in result["legacy_valid_stages"]
    assert result["legacy_prefix_windows"] == 1
    assert len(result["legacy_valid_stages"]) == 12


def test_valid_whole_rpc_does_not_establish_pre_payment_delay(dual):
    for mark in dual["windows"][2]["markers"]:
        mark[1] = mark[0] + MS
    rows, _, s = dual_trial.replay(dual)
    assert rows[2]["A"]["five"] is None
    assert s["same_as_whole_rpc"] == 24 and not s["passed"] and not s["reasons"]


def test_cross_order_clock_reversal_is_reported_separately(dual):
    w = dual["windows"][1]
    for i in (1, 4):
        w["clocks"][2][i] -= 3000 * MS
    w["markers"][2] = [v - 3000 * MS for v in w["markers"][2]]
    _, _, s = dual_trial.replay(dual)
    assert s["passed"] and s["cross_order_nonincreasing"] == 1
    assert 2 not in s["legacy_valid_stages"]
    assert "unknown" not in s["states"]


def test_warmups_audited_but_not_scored(dual):
    dual["windows"][4]["markers"][0][1] = 0
    _, _, s = dual_trial.replay(dual)
    assert s["passed"] and s["timed"] == 312 and not s["reasons"]
    assert 5 not in s["legacy_valid_stages"]


@pytest.mark.parametrize(
    "change",
    [
        lambda w: w.pop("clocks"),
        lambda w: w["clocks"].pop(),
        lambda w: w["clocks"][3].__setitem__(2, 25),
        lambda w: w["clocks"][2].__setitem__(5, 3_000 * MS),
        lambda w: w["markers"][1].append(0),
        lambda w: w["payload"][2][2].__setitem__(2, 101 * MS),
        lambda w: w["payload"][2][3].__setitem__(5, False),
        lambda w: w["after"]["values"]["X"].update(uid="B"),
        lambda w: w["before"].update(at=75),
        lambda w: w["after"].update(at=160),
        lambda w: w.update(completed=False),
        lambda w: w.update(delay="Q"),
    ],
)
def test_dual_bad_archives_are_rejected(dual, change):
    change(dual["windows"][1])
    with pytest.raises(ValueError):
        dual_trial.replay(dual)


def test_one_monotonic_schedule_required_across_timed_orders(dual):
    # Last AddItem cannot start earlier than the end of the prior RPC.
    for index in (2, 3):
        dual["windows"][0]["clocks"][4][index] += 2600 * MS
    with pytest.raises(ValueError):
        dual_trial.replay(dual)


@pytest.mark.parametrize(
    "attribute,value",
    [
        ("lower", 10),
        ("unknown", False),
        ("four", "X"),
        ("business", "fast"),
        ("samples", []),
    ],
)
def test_recheck_interval_and_choice_from_evidence(dual, attribute, value):
    rows, _, _ = dual_trial.replay(dual)
    rows[2]["A"][attribute] = value
    with pytest.raises(ValueError):
        trial.choice.summarize(rows, clocked=True)


def test_dual_exit_codes_and_duplicate_keys(dual, tmp_path, monkeypatch):
    path = tmp_path / "record"
    monkeypatch.setattr(dual_trial, "SOURCE", path)
    path.write_text(json.dumps(dual))
    assert dual_trial.main() == 0
    for mark in dual["windows"][3]["markers"]:
        mark[1] = mark[0] + MS
    path.write_text(json.dumps(dual))
    assert dual_trial.main() == 1
    path.write_text('{"check":null,' + json.dumps(dual)[1:])
    assert dual_trial.main() == 2
