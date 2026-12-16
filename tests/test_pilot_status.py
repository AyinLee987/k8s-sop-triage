"""Sanitized subprocess exit semantics and post-retry environment accounting."""

import json
import sys
from types import SimpleNamespace

import pytest
import test_batch_usage
import test_pilot_sample

from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot
from triage import pilot_status
from triage.batch_journal import Journal
from triage.lifecycle import EnvironmentError_

run = test_pilot_sample.run
lab = test_batch_usage.lab
PRIVATE = "private-debug-contents"


def fail(*args):
    raise EnvironmentError_(PRIVATE)


@pytest.mark.parametrize(
    "method,label,code,paid",
    [
        ("verify_healthy", "health", 40, False),
        ("inject", "injection", 41, False),
        ("confirm", "confirmation", 42, False),
        ("reset", "reset", 43, True),
    ],
)
def test_pilot_cli_and_batch_agree_without_showing_environment_or_answer(
    run, monkeypatch, tmp_path, capsys, method, label, code, paid
):
    out = tmp_path / "answer.json"
    monkeypatch.setattr(pilot.make_lifecycle(), method, fail)
    run.response = {**run.response, "result": PRIVATE, "environment_stage": "health"}
    monkeypatch.setattr(batch, "REPO", tmp_path)

    def invoke(cmd, **kwargs):
        monkeypatch.setattr(sys, "argv", cmd[1:])
        return SimpleNamespace(returncode=pilot.cli())

    monkeypatch.setattr(batch, "subprocess", SimpleNamespace(run=invoke, DEVNULL=-1))
    row = batch.run_one("synthetic", out, 10, [])
    console = capsys.readouterr()
    assert row["exit"] == code and row["error"] == "pilot_exit"
    assert row["environment_stage"] == label and label in console.err
    assert PRIVATE not in console.out + console.err + json.dumps(row)
    assert bool(run.commands) is paid and out.is_file() is paid
    assert row.get("total_tokens") == (23 if paid else None)
    assert "answer" not in row and row["usage_incomplete"]


@pytest.mark.parametrize("method", ["inject", "confirm"])
def test_failed_emergency_reset_takes_priority(run, monkeypatch, tmp_path, method, capsys):
    lc = pilot.make_lifecycle()
    monkeypatch.setattr(lc, method, fail)
    monkeypatch.setattr(lc, "reset", fail)
    monkeypatch.setattr(sys, "argv", ["pilot", "synthetic", "--out", str(tmp_path / "none")])
    assert pilot.cli() == 43 and not run.commands
    assert PRIVATE not in capsys.readouterr().err


def test_unrelated_programming_errors_do_not_become_environment_codes(run, monkeypatch, tmp_path):
    run.reset = "raise"
    monkeypatch.setattr(sys, "argv", ["pilot", "synthetic", "--out", str(tmp_path / "answer")])
    with pytest.raises(RuntimeError):
        pilot.cli()


@pytest.mark.parametrize("code", [0, 1, 2, 39, 44, 124, 40.0, "40", True, None])
def test_other_codes_cannot_claim_a_stage(code):
    assert pilot_status.stage(code) is None


def test_hidden_earlier_failures_retain_their_own_receipts_after_a_successful_retry(lab):
    launch, out = lab
    assert (
        launch("--max-starts", "5", reply={"error": "pilot_exit", "exit": 40, "environment_stage": "health"})
        == 1
    )
    assert (
        launch(
            "--retry-failed",
            reply={"error": "pilot_exit", "exit": 43, "environment_stage": "reset", "total_tokens": 7},
        )
        == 1
    )
    assert launch("--retry-failed", reply={"error": "pilot_exit", "exit": 43, "total_tokens": 8}) == 1
    assert launch("--retry-failed", reply={"total_tokens": 12}) == 0
    assert launch() == 0
    assert len(batch.read_runs(out / "runs.jsonl")) == 1
    summary = test_batch_usage.summary(out)
    assert "| health | 1 |" in summary and "| reset | 1 |" in summary
    assert "| All | 4 | 27 | 1 | 2 |" in summary
    receipts = [json.loads(p.read_bytes()) for p in (out / ".batch/starts").glob("*.json")]
    assert sorted(r["environment_stage"] for r in receipts if "environment_stage" in r) == ["health", "reset"]


@pytest.mark.parametrize(
    "damage",
    [
        {"environment_stage": PRIVATE},
        {"environment_stage": "reset"},
        {"exit": 41.0},
        {"state": "success"},
        {"environment_stage": None},
    ],
)
def test_damaged_receipts_are_never_quoted_or_counted(lab, damage):
    launch, out = lab
    assert launch(reply={"error": "pilot_exit", "exit": 41, "environment_stage": "injection"}) == 1
    journal = Journal(out)
    (path,) = journal.starts.glob("*.json")
    record = json.loads(path.read_bytes())
    path.write_text(json.dumps({**record, **damage}), encoding="utf8")
    with journal.publishing():
        text = batch.summarise(batch.read_runs(out / "runs.jsonl"), ["X"], journal=journal)
    assert "Usage unavailable" in text and PRIVATE not in text
    with pytest.raises((SystemExit, ValueError)):
        launch("--retry-failed", reply={"total_tokens": 23})
    assert len(list(journal.starts.glob("*.json"))) == 1


def test_stage_mismatch_with_saved_receipt_blocks_index_reuse(lab):
    launch, out = lab
    assert launch(reply={"error": "pilot_exit", "exit": 42, "environment_stage": "confirmation"}) == 1
    index = out / "runs.jsonl"
    row = json.loads(index.read_bytes())
    row.pop("environment_stage")
    index.write_text(json.dumps(row) + "\n", encoding="utf8")
    with pytest.raises(SystemExit, match="receipt"):
        launch("--retry-failed", reply={"total_tokens": 12})
