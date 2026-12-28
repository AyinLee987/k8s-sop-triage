"""Reuse the R17 input generator and literal oracle, never its assessment result."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from test_paired_cfs import ALT, BASE, CASES, HOST, POD, expected, observe

from scripts import cfs_preview as preview

COUNT = re.compile(r"(?<!\d)(\d+)/(\d+)(?!\d)")


def _display(rows):
    text = preview.table(rows)
    assert re.search(r"[\u4e00-\u9fff]", text)
    public = text + json.dumps(list(rows.values()), ensure_ascii=False)
    for private in (
        HOST,
        ALT,
        "initial",
        f"{POD}changed",
        "changed_uid_value",
        "kubepods",
        "containerd",
    ):
        assert private not in public
    assert not re.search(r"[a-fA-F0-9]{64}", public)
    displayed = {}
    prefixes = tuple(f"| {pod} |" for pod, _ in rows)
    for line in text.splitlines():
        if not line.startswith(prefixes):
            continue
        pod, name, *rest = [cell.strip() for cell in line.strip("|").split("|")]
        assert (pod, name) not in displayed
        displayed[pod, name] = " ".join(rest)
    assert displayed.keys() == rows.keys()
    return displayed


@pytest.mark.parametrize("case", CASES)
def test_literal_member_controls_and_public_rows(case):
    truth = expected(case)
    first, last = observe(case, 0), observe(case, 1)
    actual = preview.rows("demo", first, last)
    assert actual.keys() == truth.keys()
    displayed = _display(actual)
    for key, target in truth.items():
        member, line = actual[key], displayed[key]
        if target is not None:
            assert member == target
            n, d = target["counts"]
            assert (str(n), str(d)) in COUNT.findall(line)
        else:
            assert set(member) == {"status"}
            status = member["status"]
            assert (
                isinstance(status, str)
                and status.strip()
                and status not in {"ok", "no_periods"}
            )
            assert not COUNT.search(line)
            assert status in line or re.search(r"[\u4e00-\u9fff]{2,}", line)


def test_short_window_retains_exact_deltas_without_identifiers():
    first, last = observe("aligned", 0), observe("aligned", 1)
    for inventory, _ in (first, last):
        inventory[0]["uid"] = "changed_uid_value"
    last[1][HOST] = (
        last[1][HOST]
        .replace(" 600 ", " 504 ")
        .replace(str(BASE + 20000), str(BASE + 400))
    )
    actual = preview.rows("demo", first, last)
    displayed = _display(actual)
    for name, hits in (("app", 0), ("log", 4)):
        assert actual[POD, name] == {
            "first": [BASE, 20, 500],
            "last": [BASE + 400, 20 + hits, 504],
            "counts": [hits, 4],
            "status": "ok",
        }
        assert (str(hits), "4") in COUNT.findall(displayed[POD, name])


def test_import_does_not_load_triage_or_validation():
    # The parent pytest process imports the original fixtures, which also import the grader.
    root = Path(__file__).resolve().parents[1]
    code = """
import sys
sys.path.insert(0, sys.argv[1])
from scripts import cfs_preview
blocked = [name for name in sys.modules
           if name.split('.')[0] == 'triage' or name.split('.')[-1] == 'validate_injection']
assert not blocked, blocked
"""
    subprocess.run(
        [sys.executable, "-I", "-B", "-c", code, str(root)],
        check=True,
        timeout=15,
    )


@pytest.mark.parametrize(
    "value,valid",
    [
        ("600.000000000000000001", False),
        ("599.99999999999999999", False),
        ("6e2", True),
        ("6.000000000000000001e2", False),
        ("6.000e+02", True),
    ],
)
def test_exact_cfs_before_float_rounding(value, valid):
    first, last = observe("aligned", 0), observe("aligned", 1)
    last[1][HOST] = last[1][HOST].replace(" 600 ", " " + value + " ", 1)
    actual = preview.rows("demo", first, last)
    assert actual[POD, "log"] == expected("aligned")[POD, "log"]
    want = expected("aligned")[POD, "app"] if valid else {"status": "invalid_counter"}
    assert actual[POD, "app"] == want


@pytest.mark.parametrize(
    "counts,band",
    [
        (None, "missing"),
        ([0, 0], "short"),
        ([49, 49], "short"),
        ([0, 49], "short"),
        ([25, 50], "high"),
        ([24, 50], "middle"),
        ([3, 50], "middle"),
        ([3, 60], "low"),
        ([0, 50], "low"),
    ],
)
def test_band_never_calls_missing_or_short_samples_low(counts, band):
    item = {"counts": counts} if counts is not None else {"status": "unavailable"}
    assert preview.band(item) == band
