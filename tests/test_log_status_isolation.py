"""A single-run log status experiment is ineligible for existing benchmark cohorts."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_log_feedback_cli as stubs

from scripts import holmes_batch as batch
from triage import grading_feedback as grading
from triage import log_status_run as status

stub_pilot, experiment = stubs.stub_pilot, stubs.experiment
CASES = [
    {status.MODE: status.VALUE},
    {status.MODE: None},
    {status.SUMMARY: None},
    {status.SUMMARY: {"notes": 0, "turns": 0, "bytes": 0}},
]


@pytest.mark.parametrize("tag", CASES)
def test_no_private_key_plan_packet_or_assignment(tag):
    assert set(tag) <= grading.FIELDS
    for fn in (grading.assignment, grading.verified_assignment, grading.version):
        with pytest.raises(ValueError, match="single-run"):
            fn(tag)
    with pytest.raises(ValueError, match="single-run"):
        grading.check_link({}, tag)
    with pytest.raises(ValueError, match="single-run"):
        grading.check_plan(tag, [], True)
    for policy in grading.POLICIES:
        assert status.FIELDS <= policy._OTHER


@pytest.mark.parametrize("tag", CASES)
def test_answer_rejected_after_usage_before_publishing(experiment, monkeypatch, tag):
    def wrong(cmd, **kwargs):
        experiment.pilots.append(cmd)
        data = {"result": "local", "total_tokens": 42, **tag}
        Path(cmd[cmd.index("--out") + 1]).write_text(json.dumps(data), encoding="utf8")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", wrong)
    assert experiment.invoke("--repeats", "2") == 1
    assert len(experiment.pilots) == 1
    result = json.loads((experiment.out / "runs.jsonl").read_bytes())
    assert result["error"] == "unexpected_log_source_status"
    assert result["total_tokens"] == 42 and result["grade"] is None
    assert not (experiment.out / "S01-r1.json").exists()


@pytest.mark.parametrize("key", sorted(status.FIELDS))
def test_cannot_adopt_or_resume_as_ordinary(tmp_path, key):
    file = tmp_path / "row.json"
    file.write_text(json.dumps({key: None}), encoding="utf8")
    with pytest.raises(SystemExit, match="single-run"):
        batch.read_runs(file)
    with pytest.raises(SystemExit, match="single-run"):
        batch._check_adoption(SimpleNamespace(_target=lambda _: file), {}, {"app": "other"})
