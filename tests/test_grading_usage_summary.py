"""Offline CLI accounting with synthetic journals and one jointly graded packet."""

import json
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import pytest
import test_feedback_pair_inputs as source
from test_feedback_grading_groups import _grade
from test_grading_usage_binding import build, read, retry
from test_make_grading_packet import write

from scripts import compare_grades
from triage.batch_journal import Journal

lab, packet_lab = source.lab, source.packet_lab


def _summary(lab, capsys, key, *, fail=()):
    path = Path(_grade(lab, key, fail=fail))
    data = read(path)
    data["runs"][0]["note"] = "private-grader-comment"
    write(path, data)
    forbidden = {"private-", "synthetic prose", str(lab), *key}
    for link in key.values():
        answer = lab / link["answer_file"]
        forbidden.update(link[k] for k in ("packet_id", "answer_sha256", "usage_sha256", "plan_sha256"))
        forbidden.update(p.stem for p in Journal(answer.parent).starts.glob("*.json"))
        answer.unlink()
    capsys.readouterr()
    compare_grades.main(["--usage-only", str(path)])
    streams = capsys.readouterr()
    assert all(token not in streams.out + streams.err for token in forbidden)
    return json.loads(streams.out)["groups"]


def _reject(capsys, *args):
    capsys.readouterr()
    with pytest.raises(SystemExit) as stop:
        compare_grades.main(["--usage-only", *args])
    streams = capsys.readouterr()
    assert stop.value.code == 2 and not streams.out
    assert "private-" not in streams.err and "synthetic prose" not in streams.err


def test_retries_zero_passes_and_multiple_tags_remain_local_to_their_policy(lab, capsys):
    retry(lab, repeats=2)
    source.publish(lab, "private-old", source.V1, expose=True)
    source.publish(lab, "private-new", source.V2, expose=True)
    source.publish(lab, "private-new-zero-hints", source.V2)
    key = build(lab, "private-new,base,private-old,private-new-zero-hints")
    groups = _summary(lab, capsys, key, fail={"private-old", "private-new"})
    assert set(groups) == {source.NONE, source.V1, source.V2}
    ordinary = {
        "runs": 2,
        "passes": 2,
        "attempts": 3,
        "failed": 1,
        "reserved": 0,
        "jobs_retried": 1,
        "missing": 0,
        "partial": 1,
        "known_tokens": 457,
        "complete_tokens": None,
        "final_tokens": 440,
        "tokens_per_pass": None,
    }
    assert ordinary.items() <= groups[source.NONE].items()
    complete = {
        "runs": 1,
        "passes": 0,
        "attempts": 1,
        "failed": 0,
        "reserved": 0,
        "jobs_retried": 0,
        "missing": 0,
        "partial": 0,
        "known_tokens": 220,
        "complete_tokens": 220,
        "final_tokens": 220,
        "tokens_per_pass": None,
    }
    assert complete.items() <= groups[source.V1].items()
    complete.update(
        runs=2,
        passes=1,
        attempts=2,
        known_tokens=440,
        complete_tokens=440,
        final_tokens=440,
        tokens_per_pass=440.0,
    )
    assert complete.items() <= groups[source.V2].items()


@pytest.mark.parametrize("amount", [0, None, 220])
def test_an_interrupted_reservation_is_missing_even_after_a_counted_success(lab, capsys, amount):
    counters = {"total_tokens": amount, "usage_incomplete": amount is None}
    retry(lab, interrupted=True, answer=counters, row=counters)
    report = _summary(lab, capsys, build(lab))[source.NONE]
    assert report["runs"] == report["passes"] == report["reserved"] == report["jobs_retried"] == 1
    assert report["attempts"] == 2 and report["failed"] == report["partial"] == 0
    assert report["missing"] == (2 if amount is None else 1)
    assert report["known_tokens"] == report["final_tokens"] == amount
    assert report["complete_tokens"] is report["tokens_per_pass"] is None


@pytest.mark.parametrize("failure", [0, 17, None])
def test_partial_or_missing_attempts_prevent_a_complete_total(lab, capsys, failure):
    partial = {"usage_incomplete": True}
    _, failed = retry(lab, row=partial, answer=partial)
    write(failed, {**read(failed), "total_tokens": failure})
    source.publish(lab, "private-control", source.NONE)
    report = _summary(lab, capsys, build(lab, "private-control,base"))[source.NONE]
    assert report["attempts"] == 3 and report["failed"] == 1
    assert report["missing"] == int(failure is None)
    assert report["partial"] == (1 if failure is None else 2)
    assert report["known_tokens"] == 440 + (failure or 0)
    assert report["complete_tokens"] is report["final_tokens"] is report["tokens_per_pass"] is None


def test_complete_zero_usage_and_one_pass_mean_zero_tokens_per_pass(lab, capsys):
    folder = lab / "results/holmes_batch/base"
    journal = Journal(folder)
    with journal.exclusive(1):
        journal.configure({"ids": ["Q"], "shards": 1}, [], 1, planned_repeats=1)
        ticket = journal.reserve(("Q", 1), "local", False)
        answer = journal.directory / "attempts" / ticket / "Q-r1.json"
        write(answer, {"result": "synthetic prose", "total_tokens": 0})
        item = {
            "scenario": "Q",
            "repeat": 1,
            "cluster": "local",
            "exit": 0,
            "dispatch": ticket,
            "answer_file": "results/holmes_batch/base/Q-r1.json",
            "total_tokens": 0,
            "answer_sha256": sha256(answer.read_bytes()).hexdigest(),
        }
        journal.stage(1, item, answer)
        journal.publish(1, {("Q", 1)}, [], folder / "runs.jsonl")
    report = _summary(lab, capsys, build(lab))[source.NONE]
    assert report["passes"] == 1
    assert report["known_tokens"] == report["complete_tokens"] == report["final_tokens"] == 0
    assert report["tokens_per_pass"] == 0.0


@pytest.mark.parametrize("case", ["unbound", "second-grader", "bounds", "changed-receipt"])
def test_cli_rejects_invalid_inputs_and_conflicting_options_atomically(lab, capsys, case):
    _, failed = retry(lab)
    key = build(lab, bind=case != "unbound")
    path = _grade(lab, key, name="private-grades")
    extra = []
    if case == "second-grader":
        extra = [_grade(lab, key, name="private-other")]
    elif case == "bounds":
        extra = ["--bounds-only"]
    elif case == "changed-receipt":
        write(failed, {**read(failed), "total_tokens": 8888})
    _reject(capsys, path, *extra)


@pytest.mark.parametrize("state", ["failed", "reserved", "success"])
def test_a_ticket_reused_by_another_batch_cannot_be_counted_twice(lab, capsys, monkeypatch, state):
    journal, old = retry(lab, interrupted=state == "reserved")
    if state == "success":
        (old,) = (path for path in journal.starts.glob("*.json") if read(path)["state"] == "success")
    ticket = UUID(hex=old.stem)
    monkeypatch.setattr("triage.batch_journal.uuid4", lambda: ticket)
    source.publish(lab, "private-coach", source.V2)
    path = _grade(lab, build(lab, "base,private-coach"))
    _reject(capsys, path)
