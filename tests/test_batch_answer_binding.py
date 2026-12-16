"""Synthetic pilot answers and crash windows between scoring and publication."""

import json
import sys
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
import test_admission_resume as admission
from test_batch_ready import FIRST, new, row

from scripts import holmes_batch as batch
from triage import batch_journal
from triage.batch_journal import Journal

admission_trial = admission.batch

A = (
    '{\r\n  "result": "答案 A", "finish_reason": "stop", "total_tokens": 17, '
    '"num_llm_calls": 1, "answer_sha256": "untrusted"\r\n}\r\n'
).encode()
B = A.replace(b" A", b" B")
DIGEST = sha256(A).hexdigest()
REJECT = (ValueError, SystemExit)


def pilot(tmp_path, monkeypatch, data=A, exit_code=0):
    attempts = []

    def process(cmd, **kwargs):
        assert Path(cmd[1]).name == "holmes_pilot.py" and cmd[2] == "X"
        answer = Path(cmd[cmd.index("--out") + 1])
        assert answer.is_relative_to(tmp_path)
        attempts.append(answer)
        if data is not None:
            answer.write_bytes(data)
        return SimpleNamespace(returncode=exit_code)

    monkeypatch.setattr(batch, "REPO", tmp_path)
    monkeypatch.setattr(batch.subprocess, "run", process)
    return attempts


def test_run_one_grades_and_hashes_the_same_single_read(tmp_path, monkeypatch):
    out = tmp_path / "pilot.json"
    attempts = pilot(tmp_path, monkeypatch)
    opened, usage = Path.open, batch.holmes_io.usage
    reads = []

    def count(path, mode="r", *args, **kwargs):
        if path == out and "r" in mode:
            reads.append(mode)
        return opened(path, mode, *args, **kwargs)

    def swap(data):
        out.write_bytes(B)
        return usage(data)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", count)
        patch.setattr(batch.holmes_io, "usage", swap)
        rec = batch.run_one("X", out, 7, [])
    assert attempts == [out] and len(reads) == 1
    assert rec["answer"] == "答案 A" and rec["answer_sha256"] == DIGEST
    assert out.read_bytes() == B


@pytest.mark.parametrize(
    "data,exit_code",
    [
        (A, 1),
        (None, 0),
        (b"{", 0),
        (A.replace(b"stop", b"length"), 0),
        (b'{"result":"synthetic","log_window_mode":"wrong"}', 0),
    ],
)
def test_rejected_pilot_never_supplies_a_publishable_digest(tmp_path, monkeypatch, data, exit_code):
    pilot(tmp_path, monkeypatch, data, exit_code)
    rec = batch.run_one("X", tmp_path / "pilot.json", 7, [])
    assert rec.get("error") and "answer_sha256" not in rec


def change(path, replacement):
    if replacement is None:
        path.unlink()
    else:
        path.write_bytes(replacement)


def assert_unpublished(folder, *, ready=False):
    journal = folder / ".batch"
    (receipt,) = (journal / "starts").glob("*.json")
    assert json.loads(receipt.read_bytes())["state"] == "reserved"
    assert (journal / "ready-1.json").exists() is ready
    assert not (folder / "runs.jsonl").exists()


def batch_setup(tmp_path, monkeypatch):
    attempts = pilot(tmp_path, monkeypatch)
    monkeypatch.setenv("LLM_MODEL", "synthetic")
    monkeypatch.setenv("ADMIN_CONTEXT", "test")
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [{"id": "X", "answer": {}}])
    monkeypatch.setattr(
        sys, "argv", ["batch", "--scenarios", "X", "--tag", "unit", "--repeats", "1", "--max-starts", "2"]
    )
    return attempts, tmp_path / "results/holmes_batch/unit"


@pytest.mark.parametrize("family", ["admission", "holmes_batch"])
def test_lost_output_on_return_is_accounted_for_without_success_digest(request, tmp_path, monkeypatch, family):
    if family == "admission":
        cli, folder, _, attempts = request.getfixturevalue("admission_trial")
        import holmes_batch as module
    else:
        attempts, folder = batch_setup(tmp_path, monkeypatch)
        module, cli = batch, batch.main
        monkeypatch.setattr(batch, "grade", lambda *_: pytest.fail("missing output must not be graded"))
    run = module.run_one

    def lose(sid, out, *args, **kwargs):
        rec = run(sid, out, *args, **kwargs)
        assert rec["answer_sha256"] == sha256(out.read_bytes()).hexdigest()
        out.unlink()
        return rec

    monkeypatch.setattr(module, "run_one", lose)
    assert cli() == 1
    assert len(attempts) == 1
    rec = json.loads((folder / "runs.jsonl").read_bytes())
    assert rec["error"] == "missing_artifact" and "answer_sha256" not in rec
    (receipt,) = (folder / ".batch/starts").glob("*.json")
    usage = json.loads(receipt.read_bytes())
    assert usage["state"] == "failed" and usage["total_tokens"] == rec["total_tokens"] == 17


@pytest.mark.parametrize("replacement", [B, None, A.replace(b"\r\n", b"\n")], ids=["other", "lost", "newlines"])
def test_batch_answer_changes_during_grading(tmp_path, monkeypatch, replacement):
    attempts, folder = batch_setup(tmp_path, monkeypatch)

    def grade(answer, *_):
        assert answer == "答案 A"
        change(attempts[0], replacement)
        return {"auto_correct": True}

    monkeypatch.setattr(batch, "grade", grade)
    with pytest.raises(REJECT):
        batch.main()
    assert_unpublished(folder)
    assert not (folder / attempts[0].name).exists()
    with pytest.raises(SystemExit):
        batch.main()
    assert len(attempts) == 1


@pytest.mark.parametrize("replacement", [B, None], ids=["other", "lost"])
def test_admission_keeps_the_pilot_digest_until_stage(admission_trial, monkeypatch, replacement):
    cli, folder, _, attempts = admission_trial
    stage = Journal.stage

    def replace(self, shard, rec, attempt):
        assert rec["answer_sha256"] == sha256(attempt.read_bytes()).hexdigest()
        change(attempt, replacement)
        return stage(self, shard, rec, attempt)

    monkeypatch.setattr(Journal, "stage", replace)
    with pytest.raises(REJECT):
        cli("--max-starts", "2")
    assert_unpublished(folder)
    assert not (folder / attempts[0][0].name).exists()
    with pytest.raises(SystemExit):
        cli()
    assert len(attempts) == 1


def pending(tmp_path, *, legacy=False):
    journal = new(tmp_path, cap=2)
    rec = row(journal, FIRST)
    folder = journal.directory.parent
    final = folder / "X-r1.json"
    rec["answer_file"] = str(final.relative_to(tmp_path))
    if not legacy:
        rec["answer_sha256"] = DIGEST
    attempt = journal.directory / "attempts" / rec["dispatch"] / final.name
    attempt.parent.mkdir(parents=True)
    attempt.write_bytes(A)
    return journal, rec, attempt, final


@pytest.mark.parametrize("bad", [None, False, "", "0" * 64, DIGEST.upper()])
def test_invalid_explicit_digest_is_not_a_legacy_record(tmp_path, bad):
    journal, rec, attempt, final = pending(tmp_path)
    rec["answer_sha256"] = bad
    with pytest.raises(REJECT):
        journal.stage(1, rec, attempt)
    assert_unpublished(final.parent)
    assert attempt.read_bytes() == A and not final.exists()


@pytest.mark.parametrize("tamper", ["artifact", "row", "empty"])
def test_restart_checks_ready_digest_against_pilot_even_if_local_hashes_match(tmp_path, tamper):
    journal, rec, attempt, final = pending(tmp_path)
    journal.stage(1, rec, attempt)
    ready = journal.directory / "ready-1.json"
    item = json.loads(ready.read_bytes())
    if tamper == "artifact":
        attempt.write_bytes(B)
        item["sha256"] = sha256(B).hexdigest()
    else:
        item["row"]["answer_sha256"] = sha256(B).hexdigest() if tamper == "row" else None
        item["row_sha256"] = batch_journal._row_hash(item["row"])
    ready.write_text(json.dumps(item), encoding="utf8")
    manifest = journal.manifest.read_bytes()
    with pytest.raises(REJECT):
        journal.configure({}, [], 3)
    assert journal.manifest.read_bytes() == manifest
    with pytest.raises(REJECT):
        journal.publish(1, {FIRST}, [], final.parent / "runs.jsonl")
    assert_unpublished(final.parent, ready=True)
    assert attempt.exists() and not final.exists()


@pytest.mark.parametrize("replacement", [B, None], ids=["other", "lost"])
def test_publish_rechecks_after_rename_before_committing_index(tmp_path, monkeypatch, replacement):
    journal, rec, attempt, final = pending(tmp_path)
    journal.stage(1, rec, attempt)
    index = final.parent / "runs.jsonl"
    rename = Path.rename

    def replace(path, target):
        moved = rename(path, target)
        if path == attempt and moved == final:
            change(final, replacement)
        return moved

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", replace)
        with pytest.raises(REJECT):
            journal.publish(1, {FIRST}, [], index)
    assert not attempt.exists()
    assert_unpublished(final.parent, ready=True)
    final.write_bytes(A)
    assert journal.publish(1, {FIRST}, [], index) == [rec]
    assert json.loads(index.read_bytes()) == rec
    assert not (journal.directory / "ready-1.json").exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_correct_pending_answers_publish_with_or_without_the_new_field(tmp_path, legacy):
    journal, rec, attempt, final = pending(tmp_path, legacy=legacy)
    index = final.parent / "runs.jsonl"
    journal.stage(1, rec, attempt)
    assert journal.publish(1, {FIRST}, [], index) == [rec]
    assert final.read_bytes() == A and json.loads(index.read_bytes()) == rec
    assert ("answer_sha256" in rec) is not legacy
    receipt = json.loads((journal.starts / f"{rec['dispatch']}.json").read_bytes())
    assert receipt["state"] == "success" and receipt["sha256"] == DIGEST
    assert journal.configure({}, [rec], None)


def test_index_publication_does_not_complete_a_swapped_answer(tmp_path, monkeypatch):
    journal, rec, attempt, final = pending(tmp_path)
    journal.stage(1, rec, attempt)
    index = final.parent / "runs.jsonl"
    ready = journal.directory / "ready-1.json"
    store = batch_journal.write_atomic

    def interrupt(path, contents):
        store(path, contents)
        if path == index:
            final.write_bytes(B)

    with monkeypatch.context() as patch:
        patch.setattr(batch_journal, "write_atomic", interrupt)
        with pytest.raises(REJECT):
            journal.publish(1, {FIRST}, [], index)
    assert ready.exists() and json.loads(index.read_bytes()) == rec
    receipt = journal.starts / (rec["dispatch"] + ".json")
    assert json.loads(receipt.read_bytes())["state"] == "reserved"
    with pytest.raises(REJECT):
        journal.inspect([rec])
    final.write_bytes(A)
    assert journal.publish(1, {FIRST}, [rec], index) == [rec]
    journal.inspect([rec])
    assert not ready.exists()


@pytest.mark.parametrize("mismatch", ["sha256", "row_sha256"])
def test_completed_dispatch_must_match_ready_even_when_index_is_still_missing(tmp_path, mismatch):
    journal, rec, attempt, final = pending(tmp_path)
    journal.stage(1, rec, attempt)
    journal.finish(rec["dispatch"], rec, DIGEST)
    receipt = journal.starts / (rec["dispatch"] + ".json")
    stored = json.loads(receipt.read_bytes())
    stored[mismatch] = sha256(B).hexdigest()
    receipt.write_text(json.dumps(stored), encoding="utf8")
    with pytest.raises(REJECT):
        journal.publish(1, {FIRST}, [], final.parent / "runs.jsonl")
    assert (journal.directory / "ready-1.json").exists()
    assert attempt.read_bytes() == A and not final.exists()


def test_dispatch_cannot_register_an_unrelated_answer_digest(tmp_path):
    journal, rec, attempt, final = pending(tmp_path)
    with pytest.raises(REJECT):
        journal.finish(rec["dispatch"], rec, sha256(B).hexdigest())
    assert_unpublished(final.parent)
    assert attempt.read_bytes() == A
