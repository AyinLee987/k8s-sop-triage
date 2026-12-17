"""Independent finite checks for the synthetic 38-request sampling tables."""

import json
from fractions import Fraction
from itertools import product
from math import prod
from pathlib import Path

import pytest

from experiments.business import quote_sampling as sampling
from scripts.quote_report_trial import _indexes


@pytest.fixture(scope="module")
def report():
    return sampling.measure()


def test_placement_counts_and_original_fixed_strategies(report):
    assert report["counts"] == {
        "single": 38,
        "runs": 741,
        "periodic": 740,
        "tables": 76,
        "placements": 1519,
        "evaluations": 6076,
    }
    design = report["design"]
    assert (design["population"], design["draws"], design["position_base"]) == (38, 8, 0)
    assert design["choices"] == {"first8": 1, "spread8": 1, "uniform8": 48903492, "stratified8": 250000}
    assert design["strata_edges"] == [0, 4, 9, 14, 19, 23, 28, 33, 38]
    for arm in ("first8", "spread8"):
        assert design[arm] == list(_indexes(arm, 38))
    assert [(r["length"], r["placements"]) for r in report["runs"]] == [(n, 39 - n) for n in range(1, 39)]
    assert [(r["period"], r["placements"]) for r in report["periodic"]] == [(p, p) for p in range(2, 39)]


def test_one_unknown_position_and_boundary_aliases(report):
    single = report["single"]["strategies"]
    assert single == report["runs"][0]["strategies"] == report["periodic"][-1]["strategies"]
    for arm, row in single.items():
        assert row["mean_hit"] == row["mean_found"] == [4, 19]
        assert row["mean_miss"] == [15, 19]
        if arm in ("first8", "spread8"):
            assert row["worst_hit"] == [0, 1] and row["always_missed"] == 30
            assert row["worst_positions"] == sorted(set(range(38)) - set(report["design"][arm]))
        else:
            assert row["always_missed"] == row["always_hit"] == 0
    assert single["uniform8"]["worst_hit"] == [4, 19]
    assert single["uniform8"]["worst_positions"] == list(range(38))
    assert single["stratified8"]["worst_hit"] == [1, 5]
    assert single["stratified8"]["worst_positions"] == [*range(4, 19), *range(23, 38)]


def _check(row, misses, found):
    """Compare against one independently computed probability per labeled layout."""
    worst = max(misses)
    assert row["worst_positions"] == [i for i, miss in enumerate(misses) if miss == worst]
    assert row["always_missed"] == misses.count(1)
    assert row["always_hit"] == misses.count(0)
    mean = sum(misses, Fraction()) / len(misses)
    for key, value in {
        "worst_hit": Fraction(1) - worst,
        "mean_hit": 1 - mean,
        "mean_miss": mean,
        "mean_found": found,
    }.items():
        assert row[key] == [value.numerator, value.denominator]


def test_all_runs_and_periods_by_independent_sequential_draws(report):
    # For uniform sampling, condition each next draw on all previous ones
    # missing. The success probability does not depend on the positions.
    uniform = {
        count: prod(Fraction(max(0, 38 - count - i), 38 - i) for i in range(8)) for count in range(1, 39)
    }
    layers = [set(range(a, a + 4)) for a in (0, 19)]
    layers.extend(set(range(a, a + 5)) for a in (4, 9, 14, 23, 28, 33))
    for table in report["runs"] + report["periodic"]:
        if "length" in table:
            n = table["length"]
            layouts = [set(range(start, start + n)) for start in range(39 - n)]
        else:
            p = table["period"]
            layouts = [{i for i in range(38) if i % p == phase} for phase in range(p)]
        for arm, row in table["strategies"].items():
            if arm == "uniform8":
                misses = [uniform[len(layout)] for layout in layouts]
                found = sum(Fraction(8 * len(layout), 38) for layout in layouts)
            elif arm == "stratified8":
                misses = [prod(Fraction(len(s - layout), len(s)) for s in layers) for layout in layouts]
                found = sum(Fraction(len(s & layout), len(s)) for s in layers for layout in layouts)
            else:
                selections = set(_indexes(arm, 38))
                misses = [int(layout.isdisjoint(selections)) for layout in layouts]
                found = sum(len(layout & selections) for layout in layouts)
            _check(row, misses, Fraction(found, len(layouts)))
            assert row["missed_samples"] == sum(misses) * report["design"]["choices"][arm]


def test_no_wraparound_guarantees_and_period_seven_blind_spots(report):
    for arm, threshold in {"first8": 31, "spread8": 6, "uniform8": 31, "stratified8": 9}.items():
        certain = [r["length"] for r in report["runs"] if r["strategies"][arm]["worst_hit"] == [1, 1]]
        assert certain == list(range(threshold, 39))
    periodic = report["periodic"][7 - 2]["strategies"]
    assert periodic["first8"]["worst_hit"] == [1, 1]
    assert periodic["spread8"]["worst_positions"] == [4, 6]
    assert periodic["spread8"]["mean_hit"] == [5, 7]
    # Enumerate the full stratified sample space once for this case.
    hit = [0] * 7
    edges = report["design"]["strata_edges"]
    for selection in product(*(range(edges[i], edges[i + 1]) for i in range(8))):
        for phase in {i % 7 for i in selection}:
            hit[phase] += 1
    _check(periodic["stratified8"], [1 - Fraction(n, 250000) for n in hit], Fraction(8, 7))


def test_cli_publishes_complete_table_without_overwriting(tmp_path, capsys, report):
    out = tmp_path / "sampling.json"
    sampling.main(["--out", str(out)])
    assert json.loads(capsys.readouterr().out) == report["counts"]
    assert json.loads(out.read_bytes()) == report
    out.write_text("prior", encoding="utf8")
    with pytest.raises(SystemExit, match="2"):
        sampling.main(["--out", str(out)])
    assert out.read_bytes() == b"prior"
    assert list(tmp_path.iterdir()) == [out]


def test_racing_publisher_keeps_its_file_and_no_staging_artifacts(tmp_path, monkeypatch, report):
    out = tmp_path / "new.json"
    link = sampling.os.link

    def race(source, target):
        assert json.loads(Path(source).read_bytes()) == report
        Path(target).write_bytes(b"won")
        link(source, target)

    monkeypatch.setattr(sampling.os, "link", race)
    with pytest.raises(FileExistsError):
        sampling._publish(out, report)
    assert out.read_bytes() == b"won"
    assert list(tmp_path.iterdir()) == [out]
