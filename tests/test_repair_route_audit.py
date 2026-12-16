"""End-to-end repair audit using only isolated synthetic loop inputs."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import test_repair_route_capture as capture
from test_route_snapshot import done

from scripts import repair_route_audit as audit

cli = capture.cli
SCRIPT = Path(audit.__file__).resolve()


def _body(home, slow_home=True, slow_cart=0):
    rows = [done("a", "POST /cart/checkout"), done("b", "POST /cart/checkout")]
    rows.extend(done(i, "GET /", 300 if slow_home else 10) for i in range(home))
    rows.extend(done(i + home, "GET /cart", 300 if i < slow_cart else 10) for i in range(98 - home))
    return "\n".join(map(json.dumps, rows))


@pytest.mark.parametrize(
    "post,expected",
    [
        (_body(2), ["passes_only_at_observed_mix"]),
        (_body(2, False, 2), []),
        (_body(0), ["GET / no_followup", "missing_route_changes_bounds"]),
    ],
)
def test_only_the_retained_trial_can_be_flagged(cli, post, expected):
    first = _body(24)
    record, _, _ = cli(first, first, first, first, post)
    report = audit.audit(record)
    assert report["summary"] == {
        "recovery": "after_kept_trial",
        "polls": 5,
        "with_routes": 5,
        "trials": 2,
        "retained": 1,
        "flagged_retained": int(bool(expected)),
    }
    rejected, kept = report["trials"]
    assert all("flags" not in measurement for measurement in rejected["measurements"])
    assert kept["baseline"] == "r1.t1.rollback"
    assert kept["measurements"][0]["flags"] == expected


def test_aggregate_only_never_credits_a_missing_route_table(cli):
    record, _, _ = cli(_body(24), _body(2), enabled=False)
    report = audit.audit(record)
    assert report["evidence"] == "aggregate_only" and not report["summary"]["with_routes"]
    assert report["trials"][0]["measurements"][0]["flags"] == ["no_route_comparison"]


def test_rollback_recovery_has_no_retained_trial(cli):
    first = _body(24)
    record, _, _ = cli(first, first, first, _body(2))
    report = audit.audit(record)
    assert report["summary"]["recovery"] == "after_rollback" and report["final"].endswith(".rollback")
    assert report["summary"]["flagged_retained"] == report["summary"]["retained"] == 0


def _run(source, target):
    return subprocess.run(
        [sys.executable, "-IBS", str(SCRIPT), "--record", str(source), "--out", str(target)],
        cwd=source.parent,
        capture_output=True,
        timeout=15,
        check=False,
    )


def test_isolated_private_file_review_is_exclusive_and_keeps_output_small(cli, tmp_path):
    record, _, _ = cli(_body(24), _body(2))
    record["private"] = "do-not-export"
    source, target = tmp_path / "test-local.json", tmp_path / "report.json"
    source.write_text(json.dumps(record), encoding="utf-8")
    raw = source.read_bytes()
    result = _run(source, target)
    assert result.returncode == 0 and not result.stderr
    saved = target.read_bytes()
    assert (
        json.loads(saved) == audit.audit(record) and json.loads(result.stdout) == json.loads(saved)["summary"]
    )
    assert b"do-not-export" not in result.stdout + saved and b"private-" not in saved
    assert _run(source, target).returncode == 2
    assert source.read_bytes() == raw and target.read_bytes() == saved


def test_no_partial_export_from_duplicate_keys_or_last_poll_failure(cli, tmp_path):
    record, _, _ = cli(_body(24), _body(2))
    record["repair_routes"]["polls"]["r1.t1.first"]["sha256"] = "private-failure"
    source, target = tmp_path / "input.json", tmp_path / "report.json"
    for text in (json.dumps(record), '{"nested":{"x":1,"x":"private-failure"}}'):
        source.write_text(text, encoding="utf-8")
        failed = _run(source, target)
        assert failed.returncode == 2 and not target.exists()
        assert (
            not failed.stdout and b"private-failure" not in failed.stderr and b"Traceback" not in failed.stderr
        )


def test_partial_retention_reports_the_denominator_shift_even_without_snapshots(cli):
    def page_errors(home):
        rows = [done("a", "POST /cart/checkout"), done("b", "POST /cart/checkout")]
        rows.append(done("down", "GET /", 10, 503))
        rows.extend(done(i, "GET /", 300) for i in range(1, home))
        rows.extend(done(i, "GET /cart", 10) for i in range(home, 28))
        return "\n".join(map(json.dumps, rows))

    initial, partial = page_errors(24), page_errors(2)
    record, _, _ = cli(initial, partial, _body(2, False))
    for measured in (True, False):
        if not measured:
            record.pop("repair_routes")
        report = audit.audit(record)
        item = report["trials"][0]["measurements"][0]
        check = item["comparison"]
        assert item["role"] == "retained" and check["http"]["improved"] and not check["http"]["after_recovered"]
        assert "GET / more_than_double" in item["flags"]
        assert ("no_route_comparison" in item["flags"]) is not measured
