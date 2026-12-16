"""Crash and retry at the batch boundary with a synthetic pilot and a temporary journal."""

import subprocess
from hashlib import sha256

import pytest
import test_coach_experiment_cli as old
from test_cart_experiment_cli import _read, _write
from test_coach_experiment import COUNT, KEY, MODE, _empty_kind
from test_coach_experiment_v2 import V2, tagged_v2

from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot

stub_pilot, experiment, trial = old.stub_pilot, old.experiment, old.trial
FLAG = "--coach-feedback-v2"


@pytest.fixture
def lab(trial, tmp_path, monkeypatch):
    assert batch.REPO == pilot.REPO == tmp_path
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected subprocess"))
    trial.hints = False

    def ask(command, env, path):
        trial.asks.append(command)
        raw = tagged_v2(["table", "jq"]) if trial.hints else _empty_kind()
        del raw[KEY], raw["prompt_version"]
        raw["messages"][1]["content"] = command[command.index("ask") + 1]
        return raw

    monkeypatch.setattr(pilot.holmes_io, "run_cli", ask)
    return trial


def _refuse_resume(lab, flag, *options):
    paths = [
        lab.out / name for name in (".batch/plan.json", ".batch/ready-1.json", "runs.jsonl", "S01-r1.json")
    ]
    before = [p.read_bytes() if p.exists() else None for p in paths]
    starts = len(lab.pilots)
    with pytest.raises(SystemExit):
        lab.invoke(flag, "--max-starts", "3", "--repeats", "2", *options)
    assert len(lab.pilots) == starts
    assert [p.read_bytes() if p.exists() else None for p in paths] == before


@pytest.mark.parametrize("phase", ["stage", "index", "finish"])
@pytest.mark.parametrize(
    "flag,other,mode,hints",
    [
        (old.FLAG, FLAG, MODE, 0),
        (FLAG, old.FLAG, V2, 0),
        (FLAG, old.FLAG, V2, 2),
    ],
)
def test_only_the_original_version_can_resume_a_verified_answer_without_redispatch(
    lab, monkeypatch, phase, flag, other, mode, hints
):
    lab.hints = bool(hints)
    method = "stage" if phase == "stage" else "finish"
    original = getattr(batch.Journal, method)

    def interrupt(*args):
        if phase != "index":
            original(*args)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(batch.Journal, method, interrupt)
        with pytest.raises(KeyboardInterrupt):
            lab.invoke(flag, "--max-starts", "1")
    ready = lab.out / ".batch/ready-1.json"
    pending = _read(ready)["row"]
    assert pending[KEY] == mode and pending[COUNT] == hints
    _refuse_resume(lab, other)
    assert lab.invoke(flag) == 0 and not ready.exists()
    assert _read(lab.out / "runs.jsonl") == pending
    assert _read(lab.out / "S01-r1.json")[KEY] == mode
    _refuse_resume(lab, other)
    assert len(lab.pilots) == len(lab.asks) == 1


@pytest.mark.parametrize("damage", ["index_version", "answer_version", "false_zero", "false_hint"])
def test_pending_receipt_with_matching_digests_still_requires_v2_and_a_recount(lab, monkeypatch, damage):
    lab.hints = damage == "false_zero"
    original = batch.Journal.stage

    def interrupt(journal, shard, row, answer):
        if damage == "answer_version":
            # Both policies allow this unexposed transcript. Only the assignment differs.
            _write(answer, _read(answer) | {KEY: MODE})
            row = row | {"answer_sha256": sha256(answer.read_bytes()).hexdigest()}
        elif damage == "index_version":
            row = row | {KEY: MODE}
        else:
            row = row | {COUNT: int(damage == "false_hint")}
        original(journal, shard, row, answer)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(batch.Journal, "stage", interrupt)
        with pytest.raises(KeyboardInterrupt):
            lab.invoke(FLAG, "--max-starts", "1")
    _refuse_resume(lab, FLAG)
    assert not (lab.out / "S01-r1.json").exists() and len(lab.pilots) == 1


def test_reservation_alone_binds_the_version_and_unknown_usage_survives_retry(lab, monkeypatch):
    def interrupt(*args):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(pilot.holmes_io, "run_cli", interrupt)
        with pytest.raises(KeyboardInterrupt):
            lab.invoke(FLAG, "--max-starts", "1")
    assert not (lab.out / "runs.jsonl").exists() and not (lab.out / ".batch/ready-1.json").exists()
    assert _read(lab.out / ".batch/plan.json")["plan"][KEY] == V2
    _refuse_resume(lab, old.FLAG, "--retry-failed")
    lab.hints = True
    assert lab.invoke(FLAG, "--retry-failed", "--max-starts", "2") == 0
    success = _read(lab.out / "runs.jsonl")
    assert success[KEY] == V2 and success[COUNT] == 2 and len(lab.pilots) == 2
    summary = (lab.out / "summary.md").read_text(encoding="utf8")
    assert "| Unresolved | 1 | unknown | 1 | 0 |" in summary
    assert f"| All | 2 | {success['total_tokens']} | 1 | 0 |" in summary


def test_retry_after_timeout_retains_separate_costs_and_cannot_switch_versions(lab, monkeypatch):
    def timeout(*args):
        return {"error": "holmes_timeout", "exit": None, "total_tokens": 23, "usage_incomplete": True}

    with monkeypatch.context() as patch:
        patch.setattr(pilot.holmes_io, "run_cli", timeout)
        assert lab.invoke(FLAG, "--max-starts", "1") == 1
    failed = _read(lab.out / "runs.jsonl")
    attempt = batch.REPO / failed["answer_file"]
    before = attempt.read_bytes()
    assert failed["error"] and failed["usage_incomplete"] and failed["grade"] is None
    assert failed[KEY] == _read(attempt)[KEY] == V2 and failed["total_tokens"] == 23
    assert COUNT not in failed and COUNT not in _read(attempt)
    _refuse_resume(lab, old.FLAG, "--retry-failed")
    with pytest.raises(SystemExit, match="retry-failed"):
        lab.invoke(FLAG)
    with pytest.raises(SystemExit, match="limit"):
        lab.invoke(FLAG, "--retry-failed")
    assert len(lab.pilots) == 1 and not (lab.out / "S01-r1.json").exists()
    assert lab.invoke(FLAG, "--retry-failed", "--max-starts", "2") == 0
    success = _read(lab.out / "runs.jsonl")
    assert success[KEY] == V2 and success[COUNT] == 0 and success["dispatch"] != failed["dispatch"]
    assert len(lab.pilots) == 2 and attempt.read_bytes() == before
    summary = (lab.out / "summary.md").read_text(encoding="utf8")
    assert "| Failed | 1 | 23 | 0 | 1 |" in summary
    assert f"| All | 2 | {23 + success['total_tokens']} | 0 | 1 |" in summary
