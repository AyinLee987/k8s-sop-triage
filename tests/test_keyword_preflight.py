"""Temporary batch plans and fake pilot responses for the provisional keyword screen."""

import json
import subprocess
import sys
from copy import deepcopy
from types import SimpleNamespace

import pytest
import test_holmes_io
from test_batch_answer_binding import batch_setup

from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot
from triage.batch_journal import Journal

stub_pilot = test_holmes_io.stub_pilot


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected child"))
    monkeypatch.setattr(batch.experiment_identity, "model_name", lambda _: "synthetic")


@pytest.mark.parametrize(
    "expected",
    [
        None,
        [],
        "not a mapping",
        {"also": None},
        {"also": {}},
        {"also": [None]},
        {"object": []},
        {"object": {"name": False}},
        {"also": [{"object": "x"}]},
        {"also": [{"object": {"name": 1}}]},
        {"accept_cause_keywords": None},
        {"accept_cause_keywords": "xy"},
        {"accept_cause_keywords": [""]},
        {"accept_cause_keywords": ["ok", 2]},
        {"key_evidence": None},
        {"key_evidence": "xy"},
        {"key_evidence": ["  "]},
        {"key_evidence": [False]},
        {"also": [{}, {"accept_cause_keywords": ["\n"]}]},
        {"also": [{"key_evidence": ["ok", None]}]},
        {"not_cause": {}},
        {"not_cause": "abc"},
        {"not_cause": [None]},
        {"not_cause": [{}]},
        {"not_cause": [{"name": "ok"}, {"name": 23}]},
        {"not_cause": [{"name": "\t"}]},
    ],
)
def test_invalid_rule_fails_directly_and_before_batch_reservation(tmp_path, monkeypatch, expected):
    with pytest.raises(ValueError):
        batch.grade("xy", expected)
    attempts, folder = batch_setup(tmp_path, monkeypatch)
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [{"id": "X", "answer": expected}])
    with pytest.raises(SystemExit, match="keyword"):
        batch.main()
    assert not attempts and not list(Journal(folder).starts.glob("*.json"))


@pytest.mark.parametrize("shard", [[], ["--shard", "2/2"]])
@pytest.mark.parametrize("broken", [{}, {"answer": {"key_evidence": [""]}}])
def test_invalid_second_case_blocks_first_start_even_if_assigned_to_a_peer(
    tmp_path, monkeypatch, shard, broken
):
    attempts, folder = batch_setup(tmp_path, monkeypatch)
    cases = [{"id": "X", "answer": {}}, {"id": "Y", **broken}]
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: cases)
    monkeypatch.setattr(sys, "argv", [*sys.argv, "--scenarios", "X,Y", *shard])
    assert batch.shard_of(["X", "Y"], "X", 1, 2) == 2
    with pytest.raises(SystemExit, match="keyword"):
        batch.main()
    assert not attempts and not list(Journal(folder).starts.glob("*.json"))


@pytest.mark.parametrize(
    "expected",
    [
        {},
        {"object": None, "not_cause": None},
        {"object": {}, "also": [], "not_cause": []},
        {"object": {"name": ""}, "accept_cause_keywords": [], "key_evidence": []},
        {"key_evidence": ["答案"], "also": [{}, {"object": None}]},
    ],
)
def test_missing_vocabulary_does_not_block_an_investigation(tmp_path, monkeypatch, expected):
    attempts, folder = batch_setup(tmp_path, monkeypatch)
    cases = [{"id": "X", "answer": expected}, {"id": "unused", "answer": None}]
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: cases)
    assert batch.main() == 0 and len(attempts) == 1
    (row,) = batch.read_runs(folder / "runs.jsonl")
    assert row["grade"] == batch.grade("答案 A", expected)
    assert row["grade"]["keyword_status"] == "missing_rules" and row["grade"]["auto_correct"] is None


@pytest.mark.parametrize("staged", [False, True])
def test_recover_or_summarize_paid_work_without_regrading_changed_case(tmp_path, monkeypatch, staged):
    attempts, folder = batch_setup(tmp_path, monkeypatch)
    case = {"id": "X", "answer": {"accept_cause_keywords": ["A"], "key_evidence": ["答案"]}}
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [case])
    if staged:
        stage = Journal.stage

        def stop(*args, **kw):
            stage(*args, **kw)
            raise KeyboardInterrupt

        with monkeypatch.context() as patch:
            patch.setattr(Journal, "stage", stop)
            with pytest.raises(KeyboardInterrupt):
                batch.main()
        assert (folder / ".batch/ready-1.json").is_file()
    else:
        assert batch.main() == 0
    case["answer"]["key_evidence"] = [None]
    assert batch.main() == 0
    (row,) = batch.read_runs(folder / "runs.jsonl")
    assert row["grade"]["auto_correct"] is True and row["total_tokens"] == 17
    assert not (folder / ".batch/ready-1.json").exists()
    monkeypatch.setattr(sys, "argv", [*sys.argv, "--repeats", "2"])
    with pytest.raises(SystemExit, match="keyword"):
        batch.main()
    assert len(attempts) == len(list(Journal(folder).starts.glob("*.json"))) == 1


def test_pilot_cannot_change_the_saved_expected_words_for_this_batch(tmp_path, monkeypatch):
    attempts, folder = batch_setup(tmp_path, monkeypatch)
    expected = {
        "object": {"name": "A"},
        "accept_cause_keywords": ["答案"],
        "key_evidence": ["A"],
        "also": [{"object": {"name": "答案"}, "accept_cause_keywords": ["A"], "key_evidence": ["答案"]}],
        "not_cause": [{"name": "答案"}],
    }
    original = deepcopy(expected)
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [{"id": "X", "answer": expected}])
    launch = batch.run_one

    def change(*args, **kw):
        result = launch(*args, **kw)
        expected["object"]["name"] = "changed"
        expected["accept_cause_keywords"][0] = "changed"
        expected["also"][0]["key_evidence"][0] = None
        expected["not_cause"][0]["name"] = "changed"
        return result

    monkeypatch.setattr(batch, "run_one", change)
    assert batch.main() == 0 and len(attempts) == 1
    (row,) = batch.read_runs(folder / "runs.jsonl")
    assert row["total_tokens"] == 17 and row["grade"] == batch.grade("答案 A", original)
    assert row["grade"]["auto_correct"] is True and row["grade"]["decoy_named"] == ["答案"]


@pytest.mark.parametrize(
    "fields", [{}, {"answer": {}}, {"answer": {"object": {}}}, {"answer": {"cause_category": "other"}}]
)
def test_optional_console_fields_cannot_fail_a_completed_pilot(stub_pilot, tmp_path, monkeypatch, fields):
    scenario = {"id": "S01", "symptom": "slow", **fields}
    monkeypatch.setattr(pilot, "load_scenarios", lambda **_: [scenario])
    monkeypatch.setattr(pilot, "os", SimpleNamespace(environ={}))
    path = tmp_path / "attempt.json"
    calls = []
    test_holmes_io.simulate(monkeypatch, '{"result":"ok","total_tokens":17}', 0, calls)
    monkeypatch.setattr(sys, "argv", ["pilot", "S01", "--out", str(path)])
    assert pilot.main() == 0 and calls == [1]
    assert stub_pilot == ["verify_healthy", "inject", "confirm", "reset"]
    data = json.loads(path.read_bytes())
    assert data["total_tokens"] == 17 and data["result"] == "ok" and not data.get("error")


def test_pending_success_is_published_before_rejecting_a_new_invalid_repeat(tmp_path, monkeypatch):
    attempts, folder = batch_setup(tmp_path, monkeypatch)
    case = {"id": "X", "answer": {}}
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [case])
    stage = Journal.stage

    def stop(*args, **kwargs):
        stage(*args, **kwargs)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(Journal, "stage", stop)
        with pytest.raises(KeyboardInterrupt):
            batch.main()

    journal = Journal(folder)
    config = journal.manifest.read_bytes()
    case["answer"]["also"] = [None]
    monkeypatch.setattr(sys, "argv", [*sys.argv, "--repeats", "2", "--max-starts", "6"])
    with pytest.raises(SystemExit, match="keyword"):
        batch.main()
    assert len(attempts) == 1 and journal.manifest.read_bytes() == config
    assert not (journal.directory / "ready-1.json").exists()
    (row,) = batch.read_runs(folder / "runs.jsonl")
    assert row["total_tokens"] == 17 and row["grade"]["keyword_status"] == "missing_rules"
    assert (folder / "X-r1.json").is_file()
