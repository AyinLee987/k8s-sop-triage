"""Synthetic R142 exports only. No captured pages or client logs are used."""

import json
from copy import deepcopy

import pytest

from scripts import catalog_live_replay as trial


def _sample(side, n, slow):
    return {
        "namespace": "copy",
        "pod": "catalog-" + side.lower(),
        "container": "server",
        "uid": side,
        "epoch": "1",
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
    slow = {"A": 8, "B": 8}
    for i, delay in enumerate([None, "A", None, "B", None, "B", None, "A", None]):
        n = 10 + 5 * i
        before = {s: _sample(s, n, slow[s]) for s in "AB"}
        rows = []
        for side in "AB":
            slow[side] += 4 if side == delay else 1
            rows.extend(
                [[side, -1, 300_000_000, 0, True], [side, 0, 200_000_000, 0, True]]
            )
            above = 20 if (side == "B" or side == delay) else 4
            for seq in range(1, 25):
                rows.append(
                    [side, seq, 100_000_000 + (seq <= above), 100_000_000, True]
                )
        after = {s: _sample(s, n + 5, slow[s]) for s in "AB"}
        windows.append(
            {
                "stage": i + 1,
                "delay": delay,
                "before": {"at": 90 * i, "took": 0.1, "values": before},
                "after": {"at": 90 * i + 65, "took": 0.1, "values": after},
                "completed": True,
                "rows": rows[::-1],
            }
        )
    return windows


def test_repeats_and_recovery_with_warmups_excluded(data):
    original = deepcopy(data)
    results = trial.replay(data)
    assert data == original
    assert len(results) == 9
    assert [r["stage"] for r in results] == list(range(1, 10))
    assert all(r["valid"] and r["match"] for r in results)
    for r in results:
        for side in "AB":
            read = r[side]
            delayed = side == r["delay"]
            assert read["success"] == read["n"] == 5
            assert read["failed"] == read["unknown"] == 0
            assert read["slow"] == (4 if delayed else 1)
            assert read["probe"] == ("slow" if delayed else "fast")
            assert read["business"] == ("slow" if delayed or side == "B" else "fast")
    assert results[0]["A"]["median_ms"] == 100
    assert results[0]["B"]["median_ms"] == 100.000001
    assert results[0]["A"]["requests_slow"] == 4
    assert results[0]["B"]["requests_slow"] == 20


@pytest.mark.parametrize("kind", ["business", "probe", "opposite"])
def test_observed_classes_are_not_filled_from_the_schedule(data, kind):
    if kind == "business":
        row = next(r for r in data[0]["rows"] if r[:2] == ["A", 5])
        row[2] += 1
    else:
        data[0]["after"]["values"]["A"] = _sample(
            "A", 15, 10 if kind == "probe" else 13
        )
    result = trial.replay(data)[0]
    assert result["valid"] and not result["match"]
    if kind == "opposite":
        assert result["A"]["probe"] == "slow"
    else:
        assert result["A"][kind] == "undetermined"


@pytest.mark.parametrize(
    "issue", ["uncovered", "missing", "late", "ready", "warmup", "failed"]
)
def test_client_failure_precludes_paired_decision(data, issue):
    first = data[0]
    rows = first["rows"]
    if issue == "uncovered":
        first["completed"] = False
    elif issue == "missing":
        rows.pop(0)
    elif issue == "late":
        rows[0][3] += 1
    else:
        seq = {"ready": -1, "warmup": 0, "failed": 1}[issue]
        next(r for r in rows if r[:2] == ["A", seq])[4] = False
    result = trial.replay(data)[0]
    assert not result["valid"] and not result["match"]
    for s in "AB":
        assert result[s]["business"] == result[s]["probe"] == "undetermined"


@pytest.mark.parametrize("issue", ["failed", "unknown", "short", "missing_bucket"])
def test_failures_do_not_enter_duration_counts_but_unknowns_do(data, issue):
    last = data[-1]
    b = last["after"]["values"]["B"]
    if issue == "failed":
        b["failed"] = 1
    elif issue == "unknown":
        b["unknown"] = 1
        b["success"] -= 1
    elif issue == "short":
        start = last["before"]["values"]["B"]
        last["after"]["values"]["B"] = _sample(
            "B", start["count"] + 3, start["count"] - start["le"]
        )
    else:
        del b["le"]
    result = trial.replay(data)[-1]
    assert not result["valid"] and not result["match"]
    assert result["B"]["probe"] == "undetermined"
    if issue in ("failed", "unknown"):
        assert result["B"][issue] == 1
        assert result["B"]["n"] == 5
        assert result["B"]["success"] == (4 if issue == "unknown" else 5)


def test_missing_end_invalidates_the_next_continuity_check(data):
    data[1]["after"]["values"]["B"] = {"invalid": "missing page"}
    results = trial.replay(data)
    assert [r["stage"] for r in results if not r["valid"]] == [2, 3]
    for r in results[1:3]:
        assert r["B"]["n"] is None and r["B"]["slow"] is None
        assert not r["match"]


def test_counter_reversal_between_windows_is_not_ignored(data):
    data[1]["before"]["values"]["A"] = _sample("A", 14, 8)
    assert trial.replay(data)[1]["A"]["probe_reason"] == "counter_reset"


@pytest.mark.parametrize("key", ["pod", "uid", "namespace", "container", "epoch"])
def test_rejects_even_consistently_relabelled_targets(data, key):
    for item in data:
        for page in ("before", "after"):
            item[page]["values"]["A"][key] = "foreign"
    with pytest.raises(ValueError):
        trial.replay(data)


@pytest.mark.parametrize(
    "change",
    [
        lambda data: data.pop(),
        lambda data: data[0].update(stage=True),
        lambda data: data[3].update(delay="A"),
        lambda data: data[2].update(completed=1),
        lambda data: data[1]["rows"].append(data[1]["rows"][0]),
        lambda data: data[0]["before"].update(at=0.2),
        lambda data: data[0]["after"].update(at=float("nan")),
        lambda data: data[1]["before"].update(took=-1),
        lambda data: data[1]["before"].update(at=83),
        lambda data: data[2]["before"].update(took=66),
        lambda data: data[2]["after"].update(at=233),
    ],
)
def test_rejects_malformed_schedule_and_impossible_clock_bounds(data, change):
    change(data)
    with pytest.raises(ValueError):
        trial.replay(data)


def test_cli_uses_only_synthetic_export(data, monkeypatch, capsys):
    class Synthetic:
        def read_text(self, *, encoding):
            return json.dumps(data)

    monkeypatch.setattr(trial, "SOURCE", Synthetic())
    trial.main()
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 19 and "requests_slow" in lines[0]
    assert lines[-1].startswith("9\tNone\tTrue\tTrue\tB\tslow")
