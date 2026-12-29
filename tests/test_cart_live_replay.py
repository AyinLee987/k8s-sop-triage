"""Synthetic R147 controls and a separate replay of the published export."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest

from scripts import cart_live_replay as trial


def sample(side, n, slow):
    return {
        "namespace": "copy",
        "uid": side,
        "epoch": "1",
        "pod": "cart-live" if side == "C" else "redis-live",
        "container": "server" if side == "C" else "redis",
        "count": n,
        "inf": n,
        "le": n - slow,
        "total": (n + 3 * slow) / 16,
        "success": n,
        "failed": None,
        "unknown": None,
    }


@pytest.fixture
def data():
    windows = []
    slow = {"C": 4, "R": 3}
    for i, delay in enumerate([None, "C", None, "R", None, "R", None, "C", None]):
        count = 10 + 5 * i
        before = {s: sample(s, count, slow[s]) for s in "CR"}
        for s in slow:
            slow[s] += 4 if s == delay else 1
        after = {s: sample(s, count + 5, slow[s]) for s in "CR"}
        n = 5 + 25 * i
        rows = [[-1, 500_000_000, 0, True], [0, 500_000_000, 0, True]]
        above = 4 if delay is None else 20
        rows.extend(
            [j, 100_000_000 + int(j <= above), 100_000_000, True] for j in range(1, 25)
        )
        windows.append(
            {
                "stage": i + 1,
                "delay": delay,
                "completed": True,
                "before": {"at": i * 90, "took": 0.1, "values": before},
                "after": {"at": i * 90 + 65, "took": 0.1, "values": after},
                "payload": [
                    i + 1,
                    500_000_000 if i == 0 else None,
                    True if i == 0 else None,
                    1,
                    0,
                    [0, 0, 0, n, 0],
                    [0, 0, 0, n + 24, 0],
                    rows,
                ],
                "queue": {} if delay else None,
            }
        )
    return windows


def test_thresholds_recovery_and_reporting(data):
    data[1]["queue"] = {"packets": 123, "drops": 7}
    data[3]["queue"] = {"drops": 1}
    original = deepcopy(data)
    results = trial.replay(data)
    assert data == original and len(results) == 9
    assert json.loads(json.dumps(results, allow_nan=False)) == results
    for stage, result in enumerate(results, 1):
        assert result["valid"] and result["match"] and result["stage"] == stage
        delay = data[stage - 1]["delay"]
        assert result["queue"] == data[stage - 1]["queue"]
        assert result["business"] == ("slow" if delay else "fast")
        assert result["median_ms"] == (100.000001 if delay else 100)
        assert result["requests_slow"] == (20 if delay else 4)
        assert result["redis_reads"] == result["attempts"] == 24 and result["late"] == 0
        assert result["ready_ms"] == result["warmup_ms"] == 500
        assert result["seed_ms"] == (500 if stage == 1 else None)
        for s in "CR":
            p = result[s]
            assert p["probe"] == ("slow" if s == delay else "fast")
            assert p["slow"] == (4 if s == delay else 1)
            assert p["n"] == p["success"] == 5 and not p["probe_reason"]


@pytest.mark.parametrize("kind", ["business", "probe", "opposite"])
def test_valid_but_not_a_match(data, kind):
    last = data[-1]
    if kind == "business":
        last["payload"][-1][6][1] += 1  # 5 out of 24 above 100ms
    else:
        start = last["before"]["values"]["R"]
        n = start["count"]
        last["after"]["values"]["R"] = sample(
            n=n + 5, side="R", slow=n - start["le"] + (2 if kind == "probe" else 4)
        )
    result = trial.replay(data)[-1]
    assert result["valid"] and not result["match"]
    if kind == "business":
        assert result["business"] == "undetermined"
    else:
        assert result["R"]["probe"] == ("undetermined" if kind == "probe" else "slow")


@pytest.mark.parametrize(
    "fault",
    [
        "completed",
        "seed",
        "ready",
        "warmup",
        "wrong_item",
        "late",
        "missing",
        "reconnect",
        "redis",
        "redis_reset",
        "failed",
        "short",
        "unknown",
        "missing_bucket",
    ],
)
def test_invalid_window_never_classifies_other_side(data, fault):
    item = data[0]
    payload = item["payload"]
    r = item["after"]["values"]["R"]
    if fault == "completed":
        item["completed"] = False
    elif fault == "seed":
        payload[2] = False
    elif fault in ("ready", "warmup", "wrong_item"):
        payload[-1][{"ready": 0, "warmup": 1, "wrong_item": 2}[fault]][3] = False
    elif fault == "late":
        payload[-1][-1][2] += 1
    elif fault == "missing":
        payload[-1].pop()
    elif fault == "reconnect":
        payload[3:5] = [2, 1]
    elif fault == "redis":
        payload[6][3] -= 1
    elif fault == "redis_reset":
        payload[5][0] = 1
        payload[6][3] += 1
    elif fault == "short":
        item["after"]["values"]["R"] = sample("R", 13, 4)
    elif fault == "missing_bucket":
        del r["le"]
    else:
        r[fault] = 1
        if fault == "unknown":
            r["success"] -= 1
    result = trial.replay(data)[0]
    assert not result["valid"] and not result["match"]
    assert (
        result["C"]["probe"]
        == result["R"]["probe"]
        == result["business"]
        == "undetermined"
    )


def test_discontinuities(data):
    data[1]["before"]["values"]["C"] = sample("C", 14, 5)
    data[3]["after"]["values"]["R"] = {"invalid": "missing"}
    for k in [5, 6]:
        data[6]["payload"][k][3] -= 2
    results = trial.replay(data)
    assert [r["stage"] for r in results if not r["valid"]] == [2, 4, 5, 7]
    assert results[1]["C"]["probe_reason"] == "counter_reset"
    assert results[6]["client_valid"] and not results[6]["redis_continuous"]


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.pop(),
        lambda d: d[0].update(stage=True),
        lambda d: d[1].update(delay="R"),
        lambda d: d[0].update(completed=1),
        lambda d: d[0].update(grade=True),
        lambda d: d[0].update(queue={}),
        lambda d: d[3].update(queue=None),
        lambda d: d[1].update(queue={"packets": -1}),
        lambda d: d[3].update(queue={"drops": True}),
        lambda d: d[1].update(queue={"device": "eth0"}),
        lambda d: d[0]["before"].update(at=1),
        lambda d: d[2]["before"].update(at=170),
        lambda d: d[0]["before"].update(took=0),
        lambda d: d[1]["after"].update(at=float("nan")),
        lambda d: d[0]["after"].update(
            at=54.6
        ),  # scheduled reads fit only if the seed is omitted
        lambda d: d[2].update(payload=d[1]["payload"]),
        lambda d: d[0]["payload"][-1].append([1, 1, 0, True]),
    ],
)
def test_reject_bad_export(data, change):
    change(data)
    with pytest.raises(ValueError):
        trial.replay(data)


@pytest.mark.parametrize("key", ["namespace", "pod", "container", "uid", "epoch"])
def test_reject_consistently_wrong_identity(data, key):
    for window in data:
        for page in ("before", "after"):
            window[page]["values"]["R"][key] = "other"
    with pytest.raises(ValueError):
        trial.replay(data)


def test_cli_exit_status_and_queue_columns(data, monkeypatch, capsys):
    monkeypatch.setattr(
        trial, "SOURCE", SimpleNamespace(read_text=lambda encoding: json.dumps(data))
    )
    assert trial.main() == 0
    rows = capsys.readouterr().out.splitlines()
    assert len(rows) == 10 and rows[0].endswith("packets\tdrops")
    assert rows[-1].startswith("9\tNone\tTrue\tTrue\tfast")
    data[0]["payload"][-1][6][1] += 1
    assert trial.main() == 1
    data[-1]["completed"] = False
    assert trial.main() == 2
    data.pop()
    assert trial.main() == 2 and "Invalid cart export" in capsys.readouterr().err


def test_real_cart_receipts_and_read_counts():
    data = json.loads(trial.SOURCE.read_text(encoding="utf-8"))
    rows = trial.replay(data)
    assert len(rows) == 9 and all(r["valid"] and r["match"] for r in rows)
    assert all(r["redis_reads"] == r["attempts"] == 24 for r in rows)
    assert sum(r["requests_slow"] for r in rows) == 96
    assert all((r["queue"] or {}).get("drops", 0) == 0 for r in rows)
    for side in "CR":
        for row in rows:
            probe = row[side]
            assert probe["success"] == probe["n"]
            assert probe["slow"] == (probe["n"] if row["delay"] == side else 0)
    # No classifier should infer its decision from the queue counts.
    for row in data:
        if row["delay"]:
            row["queue"] = {}
    assert all(r["match"] for r in trial.replay(data))
