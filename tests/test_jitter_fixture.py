"""R318. Check the installed entry point and replay independently of RPC completion order."""

import json
import runpy
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from random import Random
from statistics import median

import pytest
import yaml

from experiments.business import jitter_entry as entry
from experiments.business import jitter_fixture as fx
from experiments.business import probe_timing_fixture as base

DELAYS = [1, 700, 900] + [1, 700, 701, 900] * 121
DELAYS.sort()
METHODS = ("business", "health")


def test_installed_script_reads_static_sibling_files(tmp_path, monkeypatch):
    manifest = Path("boutique/kubernetes-manifests-v0.10.3.yaml")
    items = [v for v in yaml.safe_load_all(manifest.read_text("utf8")) if v]
    for v in items:
        v["metadata"]["namespace"] = "boutique"
    source = tmp_path / "source.json"
    source.write_text(json.dumps({"delays": DELAYS, "extra": 1}))
    monkeypatch.setattr(fx, "SOURCE", source)
    config = fx.install(items)
    assert config["immutable"] and config["metadata"]["name"] == "measurement-entry"
    assert config["data"].keys() == {"entry.py", "probe_timing_entry.py", "delays.json"}
    assert json.loads(config["data"]["delays.json"]) == DELAYS
    assert config["data"]["probe_timing_entry.py"] == base.ENTRY.read_text("utf8")
    for filename, data in config["data"].items():
        (tmp_path / filename).write_text(data, encoding="utf8")
    monkeypatch.syspath_prepend(str(tmp_path))
    factory = runpy.run_path(str(tmp_path / "entry.py"))["Fixture"]
    fixture = factory(tmp_path)
    assert fixture.schedule("health", 100) == (0, 0)
    (tmp_path / "until").write_text("[150.5,2]")
    assert fixture.schedule("health", 100) == (1, Random(20261231805).choice(DELAYS))
    assert fixture.schedule("health", 150.5) == (0, 0)
    with pytest.raises(ValueError):
        fx.install(items, DELAYS)


@pytest.mark.parametrize(
    "bad",
    [DELAYS[:-1], DELAYS[::-1], [0] * 487, [901] * 487, [True] * 487, [2.0] * 487],
)
def test_refuse_bad_population_before_install(bad):
    with pytest.raises(ValueError):
        fx.install([], bad)


@pytest.mark.parametrize("case", [2, 3])
def test_two_locked_streams_and_bounds(tmp_path, case):
    fixture = entry.Fixture(tmp_path, DELAYS)
    flag = tmp_path / "until"
    for control in ("[", "500", "[3000,2]", "[500,1]", "[500,4]", "[500,2.0]"):
        flag.write_text(control)
        assert fixture.schedule("business", 100) == (0, 0)
    flag.write_text(json.dumps([500, case]))
    with ThreadPoolExecutor(max_workers=6) as pool:
        methods = ("business", "health", "business") * 21
        results = list(pool.map(lambda name: fixture.schedule(name, 100), methods))
    for offset, method in enumerate(METHODS):
        rng = Random(20261231800 + case * 2 + offset)
        rows = sorted(row for m, row in zip(methods, results) if m == method)
        assert rows == [
            (i + 1, rng.choice(DELAYS)) for i in range(methods.count(method))
        ]
    flag.write_text(json.dumps([500, 5 - case]))
    assert fixture.schedule("health", 100) == (0, 0)
    assert entry.Fixture.serve is entry.base.Fixture.serve


def events(case, delays=DELAYS):
    rows = []
    for offset, method in enumerate(METHODS):
        rng = Random(20261231800 + case * 2 + offset)
        for i in range(9):
            n = i if case in (2, 3) else 0
            ms = rng.choice(delays) if n else 0
            if i != 7:
                rows.append([method, n, ms, i * 10**9, ms * 10**6, i != 3, i != 4])
    return rows


@pytest.mark.parametrize("case", [1, 2, 3, 4])
def test_replay_out_of_order_and_with_pending_calls(case):
    raw = events(case)
    app = case in (2, 3)
    result = fx.activity(raw[::-1], 2, 6, f"H0{case}", DELAYS)
    for method in METHODS:
        waits = [v[2] for v in raw if v[0] == method and 2e9 <= v[3] <= 6e9]
        assert result[method] == {
            "calls": 5,
            "delayed": 5 if app else 0,
            "above_700": sum(ms > 700 for ms in waits),
            "returned": 4,
            "inactive": 1,
            "median_wait_ms": median(waits),
            "last_seq": 8 if app else 0,
            "gaps": 1 if app else 0,
        }


def test_exact_threshold_and_measured_wait_are_separate():
    delays = [700] * 487
    raw = events(2, delays)
    for row in raw:
        row[4] += 10**6
    result = fx.activity(raw, 2, 6, "H02", delays)["business"]
    assert result["above_700"] == 0 and result["median_wait_ms"] == 701


def test_require_complete_window_and_check_draws_outside_it():
    raw = events(2)
    for invalid in (raw[:4] + raw[5:], raw + [raw[-1]], raw[:8], events(3), events(1)):
        with pytest.raises(ValueError):
            fx.activity(invalid, 2, 6, "H02", DELAYS)
    for i, j, value in [
        (1, 2, 0),
        (-1, 2, 0),
        (4, 4, 0),
        (5, 1, True),
        (-1, 1, 100001),
    ]:
        altered = events(2)
        altered[i][j] = value
        with pytest.raises(ValueError):
            fx.activity(altered, 2, 6, "H02", DELAYS)
    with pytest.raises(ValueError):
        fx.activity(raw, 2, 6, "H01", DELAYS)
