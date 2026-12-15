"""Crash windows tested with synthetic local receipts only; no pilot, model or cluster."""

import json
import sys

import pytest

from triage.batch_journal import Journal

FIRST = ("X", 1)
SECOND = ("X", 2)


def test_batch_restart_does_not_turn_ready_into_permission_for_another_repeat(tmp_path, monkeypatch):
    from scripts import holmes_batch as batch

    calls = []
    stage_answer = Journal.stage

    def crash(self, *args):
        stage_answer(self, *args)
        raise KeyboardInterrupt

    def pilot(sid, out, *_, **kwargs):
        calls.append(out.name)
        out.write_text('{"result":"synthetic"}', encoding="utf8")
        return dict(scenario=sid, exit=0, wall_s=1, total_tokens=10, num_llm_calls=1, tool_calls=0)

    def invoke(*args):
        monkeypatch.setattr(sys, "argv", ["batch", "--scenarios", "X", "--tag", "unit", "--repeats", "2", *args])
        return batch.main()

    monkeypatch.setattr(batch, "REPO", tmp_path)
    monkeypatch.setenv("LLM_MODEL", "synthetic")
    monkeypatch.setenv("ADMIN_CONTEXT", "synthetic")
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [{"id": "X", "answer": {}}])
    monkeypatch.setattr(batch, "run_one", pilot)
    monkeypatch.setattr(batch, "grade", lambda *_: {"auto_correct": False})
    with monkeypatch.context() as patch:
        patch.setattr(Journal, "stage", crash)
        with pytest.raises(KeyboardInterrupt):
            invoke("--max-starts", "1")
    with pytest.raises(SystemExit, match="no failed"):
        invoke("--retry-failed", "--max-starts", "2")
    folder = tmp_path / "results/holmes_batch/unit"
    assert (folder / ".batch/ready-1.json").is_file() and not (folder / "runs.jsonl").exists()
    with pytest.raises(SystemExit, match="limit reached"):
        invoke()
    assert calls == ["X-r1.json"] and (folder / "X-r1.json").is_file()
    assert invoke("--max-starts", "2") == 0
    assert calls == ["X-r1.json", "X-r2.json"]


def new(tmp_path, family="admission", cap=1, **settings):
    folder = tmp_path / "results" / family / "unit"
    journal = Journal(folder, family=family)
    with journal.exclusive(1):
        journal.configure(settings, [], cap)
    return journal


def row(journal, key, *, retry=False):
    return {
        "scenario": key[0], "repeat": key[1], "cluster": "test",
        "dispatch": journal.reserve(key, "test", retry), "exit": 0,
    }


def stage(journal, *, retry=False, sharded=False):
    rec = row(journal, FIRST, retry=retry)
    if sharded:
        rec["shard"] = "2/2"
    rec["answer_file"] = f"results/{journal.family}/unit/X-r1.json"
    answer = journal.directory / "attempts" / rec["dispatch"] / "X-r1.json"
    answer.parent.mkdir(parents=True)
    answer.write_text('{"result":"synthetic"}', encoding="utf8")
    journal.stage(2 if sharded else 1, rec, answer)
    return rec, answer


@pytest.mark.parametrize("family", ["admission", "holmes_batch"])
@pytest.mark.parametrize("stop", ["stage", "rename", "index", "finish"])
def test_ready_is_success_for_retry_eligibility_and_can_still_publish(tmp_path, family, stop):
    journal = new(tmp_path, family)
    rec, attempt = stage(journal)
    ready = journal.directory / "ready-1.json"
    folder = journal.directory.parent
    path = folder / "runs.jsonl"
    jobs = {FIRST, SECOND}
    existing = []
    if stop != "stage":
        attempt.rename(folder / attempt.name)
    if stop in ("index", "finish"):
        existing = [rec]
        path.write_text(json.dumps(rec) + "\n", encoding="utf8")
    if stop == "finish":
        journal.finish(rec["dispatch"], rec, json.loads(ready.read_bytes())["sha256"])

    before = journal.manifest.read_bytes()
    with pytest.raises(SystemExit, match="no failed"):
        journal.configure({}, existing, 2, retry_jobs=jobs)
    assert journal.manifest.read_bytes() == before
    assert ready.exists() and len(list(journal.starts.iterdir())) == 1

    assert journal.configure({}, existing, None)
    assert journal.publish(1, jobs, existing, path) == [rec]
    assert not ready.exists() and json.loads(path.read_bytes()) == rec
    with pytest.raises(SystemExit, match="limit reached"):
        journal.reserve(SECOND, "test", False)
    assert journal.configure({}, [rec], 2)
    assert journal.reserve(SECOND, "test", False)


@pytest.mark.parametrize("prior", ["failed", "interrupted", "failure_before_finish"])
def test_ready_overrides_older_unsuccessful_attempt_for_that_job(tmp_path, prior):
    journal = new(tmp_path, cap=2)
    old = dict(row(journal, FIRST), error="pilot_exit", exit=1)
    existing = [] if prior == "interrupted" else [old]
    if prior == "failed":
        journal.finish(old["dispatch"], old)
    assert journal.configure({}, existing, None, retry_jobs={FIRST})
    current, _ = stage(journal, retry=True)
    with pytest.raises(SystemExit, match="no failed"):
        journal.configure({}, existing, 3, retry_jobs={FIRST, SECOND})
    assert json.loads(journal.manifest.read_bytes())["max_starts"] == 2
    assert journal.publish(1, {FIRST, SECOND}, existing, journal.directory.parent / "runs.jsonl") == [current]


@pytest.mark.parametrize(
    "damage", ["json", "row", "failed", "receipt", "bad_exit", "bad_error", "digest", "answer", "owner", "ticket"]
)
@pytest.mark.parametrize("retry", [False, True])
def test_damaged_ready_blocks_shared_increase_before_plan_write(tmp_path, damage, retry):
    plan = {"ids": ["X", "Y"], "shards": 2}
    journal = new(tmp_path, "holmes_batch", 2, **plan)
    other = ("Y", 1)
    row(journal, other)  # legitimate interrupted reservation on shard 1
    rec, answer = stage(journal, sharded=True)
    path = journal.directory / "ready-2.json"
    data = json.loads(path.read_bytes())
    if damage == "json":
        path.write_bytes(b"{")
    elif damage == "row":
        path.write_text("{}", encoding="utf8")
    elif damage == "answer":
        answer.write_text('{"result":"changed"}', encoding="utf8")
    elif damage == "owner":
        path.rename(journal.directory / "ready-1.json")
    elif damage == "digest":
        path.write_text(json.dumps({**data, "sha256": "bad"}), encoding="utf8")
    elif damage == "receipt":
        journal.finish(rec["dispatch"], dict(rec, error="pilot_exit", exit=1))
    else:
        if damage == "failed":
            rec.update(error="pilot_exit", exit=1)
        elif damage == "bad_exit":
            rec.update(exit=False)
        elif damage == "bad_error":
            rec.update(error=0)
        else:
            rec.update(dispatch="0" * 32)
        path.unlink()
        journal.stage(2, rec, answer)

    before = journal.manifest.read_bytes()
    with pytest.raises((SystemExit, ValueError)):
        journal.configure(plan, [], 3, retry_jobs={other} if retry else None)
    assert journal.manifest.read_bytes() == before and answer.exists()


def test_another_shard_can_retry_a_real_interruption_with_a_valid_pending_peer(tmp_path):
    plan = {"ids": ["X", "Y"], "shards": 2}
    journal = new(tmp_path, "holmes_batch", 2, **plan)
    other = ("Y", 1)
    previous = row(journal, other)
    stage(journal, sharded=True)
    with pytest.raises(SystemExit, match="no failed"):
        journal.configure(plan, [], 3, retry_jobs={FIRST})
    assert journal.configure(plan, [], 3, retry_jobs={other})
    assert journal.reserve(other, "test", True) != previous["dispatch"]
    assert (journal.directory / "ready-2.json").is_file()


def test_active_peer_without_ready_neither_grants_nor_blocks_retry(tmp_path):
    plan = {"ids": ["X", "Y"], "shards": 2}
    journal = new(tmp_path, "holmes_batch", 2, **plan)
    in_progress = row(journal, FIRST)
    partial = journal.directory / "attempts" / in_progress["dispatch"] / "X-r1.json"
    partial.parent.mkdir(parents=True)
    partial.write_bytes(b"{")
    other = ("Y", 1)
    with pytest.raises(SystemExit, match="no failed"):
        journal.configure(plan, [], 3, retry_jobs={other})
    failed = dict(row(journal, other), error="pilot_exit", exit=1, shard="1/2")
    journal.finish(failed["dispatch"], failed)
    assert journal.configure(plan, [failed], 3, retry_jobs={other})
    assert journal.reserve(other, "test", True) != failed["dispatch"]
    assert partial.read_bytes() == b"{"
