"""R328. Offline checks of the public timing page and the separate intervention audit."""

import json
from copy import deepcopy
from pathlib import Path
from random import Random

import pytest
import yaml

from experiments.business import rpc_split_fixture as fx
from triage.lifecycle import load_boutique_v4

MS, NS = 10**6, 10**9
DELAYS = list(range(1, 488))


def test_manifest_is_common_and_only_network_injection_differs():
    path = Path("boutique/kubernetes-manifests-v0.10.3.yaml")
    items = [v for v in yaml.safe_load_all(path.read_text("utf8")) if v]
    for item in items:
        item["metadata"]["namespace"] = "boutique"
    with pytest.raises(ValueError):
        fx.install(items, DELAYS[::-1])
    config = fx.install(items, DELAYS)
    assert config["immutable"]
    assert config["data"].keys() == {"entry.py", "delays.json"}
    assert config["data"]["entry.py"] == fx.ENTRY.read_text("utf8")
    compile(config["data"]["entry.py"], "entry.py", "exec")
    assert json.loads(config["data"]["delays.json"]) == DELAYS
    original = next(v for v in load_boutique_v4() if v["id"] == "FL08")
    assert fx.shape(original, "H01") == original
    for case in ("H02", "H03", "H04"):
        changed = fx.shape(original, case)
        assert (
            changed["inject"] == original["inject"][:7]
            and len(original["inject"]) == 10
        )
        assert changed["confirm"]["checks"] == original["confirm"]["checks"][:1]
        assert changed["answer"] == original["answer"]
    with pytest.raises(ValueError):
        fx.shape(original, "H05")


def _row(t, before=MS, catalog=2 * MS, after=3 * MS, method="business"):
    stop = before + catalog
    full = stop + after
    spans = [[before, stop, True]] if method == "business" else []
    return [method, 0, 0, t * NS, 0, True, True, t * NS + full, full, spans]


def _events(case=2, count=40):
    rows = []
    for i, method in enumerate(("business", "health")):
        active = case == 4 or (case in (2, 3) and not i)
        rng = Random(20261232800 + case * 2 + i)
        rows.append(_row(0, method=method))
        for n in range(1, count + 2):
            ms = rng.choice(DELAYS) if active else 0
            wait = ms * MS + 20 if active else 0
            row = _row(
                n,
                before=MS + (wait if case != 3 else 0),
                after=MS + (wait if case == 3 else 0),
                method=method,
            )
            if active:
                row[1:3] = n, ms
                row[4] = wait
            rows.append(row)
    return rows


def _audit(rows, case=2, count=40):
    return fx.activity(rows, 1, count + 0.75, f"H0{case}", DELAYS)


@pytest.mark.parametrize("case", [1, 2, 3, 4])
def test_replay_independent_streams_in_completion_order(case):
    rows = _events(case)[::-1]
    report = _audit(rows, case)
    assert report["eligible"]
    for method in ("business", "health"):
        status = report[method]
        active = case == 4 or (case in (2, 3) and method == "business")
        assert status["records"] == 42
        assert status["pre_window"] and status["post_window"]
        assert status["last_start_to_cut_ms"] == 750
        assert status["last_seq"] == (41 if active else 0)
        assert status["calls"] == status["completed"] == status["eligible_n"] == 40
        assert status["eligible_rate"] == 1
        assert status["delayed"] == status["planned"] == (40 if active else 0)
        assert status["excluded"] == {"start_outside": 2}
    assert fx.page(rows, 1, 40.75)["total"]["n"] == 40


def test_timing_page_does_not_consult_wait_draws_or_client_activity():
    rows = [_row(1, 150 * MS, 1, 0), _row(2, 150 * MS + 1, MS, 3 * MS)]
    rows[0][6] = False
    expected = {
        "total": {"n": 2, "median_ms": 152.0, "slow": 2},
        "before": {"n": 2, "median_ms": 150.0, "slow": 1},
        "catalog": {"n": 2, "median_ms": 0.5, "slow": 0},
        "after": {"n": 2, "median_ms": 1.5, "slow": 0},
    }
    assert fx.page(rows, 1, 3) == expected
    for row in rows:
        for i in (1, 2, 4, 6):
            row[i] = object()
    assert fx.page(rows, 1, 3) == expected


def test_inclusive_endpoints_and_no_fallback_to_health_or_another_window():
    rows = [_row(1), _row(2, method="health"), _row(3)]
    rows[2][7] = 4 * NS
    assert fx.page(rows, 1, 4)["total"]["n"] == 2
    rows[2][7] += 1
    assert fx.page(rows, 2, 4) == {
        k: {"n": 0, "median_ms": None, "slow": 0} for k in fx.PARTS
    }


def test_shared_exclusions_and_uncensored_denominator():
    rows = _events(1)
    rows[1][5] = False
    rows[2][9] = []
    rows[3][9] *= 2
    rows[4][9][0][2] = False
    rows[5][9][0][1] = rows[5][8] + 1
    rows[6][7] = rows[6][3] - 1
    rows[40][7] = 41 * NS
    rows[7][6] = False
    report = _audit(rows, 1)
    b = report["business"]
    assert not report["eligible"] and b["inactive"] == 1
    assert b["calls"] == 40 and b["completed"] == 38 and b["eligible_n"] == 33
    assert b["excluded"] == {
        "start_outside": 2,
        "end_outside": 1,
        "wall_backwards": 1,
        "handler_failed": 1,
        "no_catalog": 1,
        "multiple_catalog": 1,
        "catalog_failed": 1,
        "unordered": 1,
    }
    assert all(v["n"] == 33 for v in fx.page(rows, 1, 40.75).values())


@pytest.mark.parametrize(
    ("count", "bad", "ok"),
    [
        (29, 0, False),
        (30, 0, True),
        (33, 3, True),
        (33, 4, False),
        (40, 4, True),
        (40, 5, False),
    ],
)
def test_thresholds(count, bad, ok):
    rows = _events(3, count)
    for i in range(1, bad + 1):
        rows[i][9][0][2] = False
        rows[i][4] = 0
    result = _audit(rows, 3, count)
    assert result["eligible"] is ok
    b = result["business"]
    assert b["planned"] == count and b["delayed"] == count - bad
    assert b["eligible_rate"] == round((count - bad) / count, 6)


def test_absent_coverage_and_unknown_rate_are_not_usable():
    rows = _events()
    assert not _audit(rows[2:])["eligible"]
    assert not _audit(rows[:43])["eligible"]
    empty = _audit([])
    assert empty["business"]["eligible_rate"] is None and not empty["eligible"]


@pytest.mark.parametrize("case", [2, 3, 4])
def test_a_correct_total_with_wait_on_wrong_side_is_not_proof(case):
    rows = _events(case)
    r = rows[7]
    start = r[4] if case == 3 else 0
    r[9] = [[start, start + 2 * MS, True]]
    with pytest.raises(ValueError):
        _audit(rows, case)


@pytest.mark.parametrize(
    ("index", "field", "value"),
    [
        (1, 1, True),
        (1, 1, 100001),
        (1, 3, 1.5),
        (1, 4, 0),
        (1, 5, 1),
        (1, 6, None),
        (1, 7, False),
        (1, 8, -1),
        (1, 9, [[0, 1, 1]]),
        (1, 9, [[0, 1]]),
        (41, 2, 999),
        (43, 1, 1),
        (43, 9, [[0, 1, True]]),
    ],
)
def test_reject_bad_measurements_and_draws_outside_window(index, field, value):
    rows = _events()
    rows[index][field] = value
    with pytest.raises(ValueError):
        _audit(rows)


def test_reject_mixed_or_duplicate_streams_and_expose_pending_tail_gaps():
    rows = _events()
    for bad in (rows + [rows[2]], rows[:15] + rows[16:], _events(1), _events(4)):
        with pytest.raises(ValueError):
            _audit(bad)
    more = _events(count=42)
    del more[41]
    b = _audit(more)["business"]
    assert b["gaps"] == 1 and b["last_seq"] == 43
    mixed = deepcopy(rows)
    mixed[43][1:3] = rows[1][1:3]
    mixed[43][4] = rows[1][4]
    mixed[43][8] += rows[1][4]
    with pytest.raises(ValueError):
        _audit(mixed)
