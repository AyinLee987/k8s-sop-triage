"""Synthetic V4 controls for the validator and the independent rubric calculation."""

import json
from collections import Counter
from itertools import product
from pathlib import Path

import pytest

from scripts import grading_rule_controls as controls


def test_oracle_coverage_and_verdict_counts():
    # Each cause has four correct-location mechanisms, four uncertain-location
    # mechanisms and one wrong-location placeholder, each decidable or not.
    cells = set(product(("对", "没定"), ("对", "如实未定", "没定", "错"))) | {
        ("错", "-")
    }
    assert len(controls.CELLS) == len(cells) == 9 and set(controls.CELLS) == cells
    flags = (False, True)
    assert len(controls.CLAIMS) == 12
    assert set(controls.CLAIMS) == set(product(("通过", "部分", "错"), flags, flags))
    expected = Counter()
    for size in (1, 2):
        for mask in product(flags, repeat=size):
            seen = set()
            for row, link, result in controls._cases(mask):
                assert row["run"] == "XX01-A"
                assert link["cause_decidable"] == {
                    f"XX01#{i}": flag for i, flag in enumerate(mask, 1)
                }
                assert [c["cause"] for c in row["causes"]] == link["cause_ids"][::-1]
                assert row["extra_count"] == len(row["extra"])
                seen.add(
                    (
                        tuple((c["location"], c["mechanism"]) for c in row["causes"]),
                        bool(row["extra"]),
                    )
                )
                expected[result] += 1
            assert seen == set(product(product(cells, repeat=size), flags))
    # Of the 18 cell/flag choices, 2 are strict, 3 earn credit and 10 lack a correct location.
    assert expected == {
        ("通过", True, True): 2 + 2**2,
        ("通过", True, False): (3 + 3**2) - (2 + 2**2),
        ("错", False, False): 2 * (10 + 10**2),
        ("部分", False, False): 452,
    }


def test_validator_accepts_exactly_one_claim_per_case_without_reading_files(
    monkeypatch,
):
    with monkeypatch.context() as patch:
        patch.setattr(
            Path, "open", lambda *a, **kw: pytest.fail("unexpected file access")
        )
        report = controls.run()
    assert report["errors"] == {}
    assert report["totals"] == {
        "cases": 684,
        "checks": 8208,
        "true_accept": 684,
        "true_reject": 7524,
        "false_accept": 0,
        "false_reject": 0,
    }
    assert [g["decidable"] for g in report["by_decidable"]] == [
        [False],
        [True],
        [False, False],
        [False, True],
        [True, False],
        [True, True],
    ]
    for group in report["by_decidable"]:
        cases = 2 * 9 ** len(group["decidable"])
        assert group["cases"] == group["true_accept"] == cases
        assert group["checks"] == cases * 12
        assert group["true_reject"] == cases * 11
        assert group["false_accept"] == group["false_reject"] == 0


def test_controls_detect_both_previous_errors(monkeypatch, tmp_path):
    def loose(row, link):
        # Deliberately ignore decidability and conflate the two failure verdicts.
        def found(c):
            return c["location"] == "对" and c["mechanism"] in ("对", "如实未定")

        passed = not row["extra"] and all(map(found, row["causes"]))
        strict = passed and all(c["mechanism"] == "对" for c in row["causes"])
        if (row["verdict"] == "通过", row["pass"], row["strict_pass"]) != (
            passed,
            passed,
            strict,
        ):
            raise ValueError("synthetic rejection")

    monkeypatch.setattr(controls.compare_grades, "_labels", loose)
    path = tmp_path / "loose.json"
    assert controls.main(["--out", str(path)]) == 1
    report = json.loads(path.read_bytes())
    assert report["errors"] == {
        "swapped_failure_verdict": 664,
        "wrong_pass": 8,
        "rejected_valid": 8,
    }
    assert report["totals"]["false_accept"] == 672
    assert report["totals"]["false_reject"] == 8
    assert [g["false_reject"] for g in report["by_decidable"]] == [0, 1, 0, 2, 2, 3]


def test_cli_uses_deterministic_new_files_only(monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(tmp_path)
    assert controls.main([]) == 0
    default = tmp_path / "grading-rule-controls.json"
    original = default.read_bytes()
    assert json.loads(capsys.readouterr().out) == json.loads(original)["totals"]
    assert (
        b"XX01" not in original and b"dummy" not in original and b"\r" not in original
    )
    assert controls.main(["--out", "another.json"]) == 0
    assert (tmp_path / "another.json").read_bytes() == original
    with pytest.raises(SystemExit) as exc:
        controls.main([])
    assert exc.value.code == 2 and default.read_bytes() == original
