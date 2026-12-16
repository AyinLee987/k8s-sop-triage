"""Direct line-level checks of the retry oracle, using no Holmes installation or saved evidence."""

import json
from itertools import combinations_with_replacement

import pytest

from scripts import log_retry_controls as controls


def test_oracle_replays_concrete_rows_including_boundary_and_missing_stamps():
    args = ("ERROR", "null", (0, 2))
    assert controls._filter(*args, "err", 1) == (0, 0, 0)
    assert controls._filter(*args, "error NULL", 3) == (1, 1, 0)
    assert controls._filter(*args, "error", 3) == (1, 0, 0)
    for stamp in (None, 0, 2):
        assert controls._filter(*args, "error", stamp) == (1, 0, 1)


def test_projecting_equal_rows_keeps_full_batch_extrema():
    old = ("ERROR", "null", (0, 2))
    new = ("NULL|err", "ERROR", (1, 2))
    lines = [("#", 1), ("ERR", 1), ("NULL", None), ("Error", 3), ("Error#Null", 1)]
    before = [controls._filter(*old, *line) for line in lines]
    after = [controls._filter(*new, *line) for line in lines]
    # Independently enumerate the raw batches before coalescing row signatures.
    counts = {}
    for n in range(5):
        for rows in combinations_with_replacement(lines, n):
            matched = [body for body, _ in rows if "Error" in body]
            excluded = matched.count("Error#Null")
            hits = sum(body in {"ERR", "NULL"} for body, _ in rows)
            counts.setdefault((n, len(matched), excluded), set()).add(hits)
    assert controls._worlds(before, after, 4) == {
        key: (min(values), max(values)) for key, values in counts.items()
    }


@pytest.mark.parametrize(
    "include,exclude,window,want",
    [
        ("null", "ERROR", None, (0, 1)),  # Swap include and exclude.
        ("null", None, None, (1, 2)),
        ("error|null", "null", None, (2, 2)),  # Two survivors even with limit=1.
        ("ERROR", "err", (-1, 3), (0, 0)),
        ("ERROR", "null", (1, 2), (0, 0)),
        ("ERROR", "null", (2, 4), (0, 2)),
    ],
)
def test_four_row_examples(include, exclude, window, want):
    from triage.log_retry_bounds import estimate

    def query(inc, exc, span):
        return next(
            (args, rows)
            for args, rows in controls._queries((span,), controls._TERMS)
            if (args["filter"], args["exclude_filter"]) == (inc, exc)
        )

    previous, before = query("ERROR", "null", (0, 2))
    current, after = query(include, exclude, window)
    assert controls._worlds(before, after, 4)[4, 3, 1] == want
    assert estimate(previous, current, total=4, matched=3, excluded=1) == list(want)


def test_estimator_matches_small_exhaustive_control():
    assert controls.run(quick=True) == {
        "synthetic": True,
        "max_rows": 2,
        "line_types": 54,
        "query_pairs": 1134,
        "cases": 5796,
        "exact_counts": 3980,
        "mismatches": 0,
        "missed_outcomes": 0,
        "loose_bounds": 0,
        "invalid": 0,
    }


def test_detects_unattainable_and_missing_endpoints():
    wide = controls.run(lambda *a, **kw: [0, kw["total"]], quick=True)
    assert wide["mismatches"] == wide["loose_bounds"] == 3200
    assert wide["first_mismatch"]["actual"] == [0, 1]
    narrow = controls.run(lambda *a, **kw: [0, 0], quick=True)
    assert narrow["mismatches"] == narrow["missed_outcomes"] > 0
    invalid = controls.run(lambda *a, **kw: [False, False], quick=True)
    assert invalid["mismatches"] == invalid["invalid"] == invalid["cases"]


@pytest.mark.parametrize("fail", [False, True])
def test_cli_fails_on_disagreement_and_never_replaces_report(monkeypatch, tmp_path, capsys, fail):
    report = {"mismatches": int(fail)}
    monkeypatch.setattr(controls, "run", lambda: report)
    path = tmp_path / "report.json"
    assert controls.main(["--out", str(path)]) == int(fail)
    assert json.loads(capsys.readouterr().out) == json.loads(path.read_bytes()) == report
    path.write_bytes(b"prior report")
    with pytest.raises(SystemExit) as exc:
        controls.main(["--out", str(path)])
    assert exc.value.code == 2 and path.read_bytes() == b"prior report"
