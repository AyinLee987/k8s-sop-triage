"""Opt-in cost receipts for temporary graded jobs. No real answers, credentials or dispatches."""

import json
from hashlib import sha256
from pathlib import Path

import pytest
import test_feedback_pair_inputs as source
from test_feedback_grading_groups import _grade
from test_make_grading_packet import write

from scripts import compare_grades, make_grading_packet
from triage.batch_journal import Journal
from triage.grading import digest, packet_id

lab, packet_lab = source.lab, source.packet_lab
FIELD = "usage_sha256"


def read(path):
    return json.loads(path.read_bytes())


def retry(root, *, repeats=1, answer=None, row=None, with_hash=True, interrupted=False):
    """The first attempt fails or is interrupted. Only the successful retry enters the index."""
    folder = root / "results/holmes_batch/base"
    journal = Journal(folder)
    jobs = {("Q", i) for i in range(1, repeats + 1)}
    with journal.exclusive(1):
        journal.configure(
            {"ids": ["Q"], "shards": 1, "prompt": "auto"}, [], repeats + 1, planned_repeats=repeats
        )
        failed = journal.reserve(("Q", 1), "local", False)
        if not interrupted:
            journal.finish(
                failed, {"scenario": "Q", "repeat": 1, "error": "pilot_exit", "exit": 1, "total_tokens": 17}
            )
        rows = []
        for job in sorted(jobs):
            rep = job[1]
            ticket = journal.reserve(job, "local", retry=rep == 1)
            name = f"Q-r{rep}.json"
            attempt = journal.directory / "attempts" / ticket / name
            write(attempt, {"result": "synthetic prose", "total_tokens": 220, **(answer or {})})
            item = {
                "scenario": "Q",
                "repeat": rep,
                "cluster": "local",
                "exit": 0,
                "dispatch": ticket,
                "answer_file": (folder / name).relative_to(root).as_posix(),
                "total_tokens": 220,
                **(row or {}),
            }
            if with_hash:
                item["answer_sha256"] = sha256(attempt.read_bytes()).hexdigest()
            journal.stage(1, item, attempt)
            rows = journal.publish(1, jobs, rows, folder / "runs.jsonl")
    return journal, journal.starts / f"{failed}.json"


def build(root, tags="base", *, bind=True, out="blind"):
    flags = ["--bind-usage"] if bind else []
    make_grading_packet.main(["--tags", tags, "--out", out, *flags])
    return read(root / out / "blind_key.json")


def compare(path):
    _, key = compare_grades.load(path)
    return compare_grades.tokens(key)


def test_digest_covers_only_the_job_and_all_its_attempts_without_locks_or_reopening_answers(lab, monkeypatch):
    retry(lab, repeats=2)
    source.publish(lab, "coach", source.V2, repeats=2, expose=True)
    banned = set()
    original = Path.open

    def check_open(self, *args, **kwargs):
        if self.suffix == ".lock" or self in banned:
            pytest.fail("unexpected lock or second access to a graded answer")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", check_open)
    key = build(lab, "coach,base")
    prompt = (lab / "blind/gemini_prompt.md").read_text(encoding="utf8")
    assert len(key) == 4 and FIELD not in prompt
    for link in key.values():
        answer = lab / link["answer_file"]
        journal = Journal(answer.parent)
        receipts = {p.stem: read(p) for p in journal.starts.glob("*.json")}
        records = {
            ticket: record
            for ticket, record in receipts.items()
            if (record["scenario"], record["repeat"]) == ("Q", link["repeat"])
        }
        assert len(records) == 1 + int((link["tag"], link["repeat"]) == ("base", 1))
        assert link[FIELD] == digest(records) and link[FIELD] not in prompt
        assert all(ticket not in prompt for ticket in records)
        answer.unlink()
        banned.add(answer)
    path = _grade(lab, key)
    expected = dict.fromkeys(key, 220)
    assert compare(path) == expected
    for tag in ("base", "coach"):
        manifest = lab / f"results/holmes_batch/{tag}/.batch/plan.json"
        write(manifest, {**read(manifest), "max_starts": 100})
    assert compare(path) == expected


@pytest.mark.parametrize("change", ["amount", "missing", "forgotten", "reticket", "success", "success_removed"])
def test_comparison_rechecks_receipts_even_when_the_index_and_plan_hashes_match(lab, change):
    journal, failed = retry(lab)
    path = _grade(lab, build(lab))
    if change.startswith("success"):
        (receipt,) = (p for p in journal.starts.glob("*.json") if p != failed)
    else:
        receipt = failed
    if change == "reticket":
        config = read(journal.manifest)
        new_ticket = "b" * 32
        config["tickets"][new_ticket] = config["tickets"].pop(receipt.stem)
        receipt.rename(journal.starts / f"{new_ticket}.json")
        write(journal.manifest, config)
    elif change in ("amount", "success"):
        write(receipt, {**read(receipt), "total_tokens": 123})
    else:
        receipt.unlink()
        if change == "forgotten":
            config = read(journal.manifest)
            del config["tickets"][receipt.stem]
            write(journal.manifest, config)
    with pytest.raises(ValueError):
        compare(path)


def test_default_packet_is_independent_of_a_later_change_to_a_failed_receipt(lab):
    _, failed = retry(lab)
    key = build(lab, bind=False)
    assert FIELD not in key["Q-A"]
    write(failed, {**read(failed), "total_tokens": 123})
    assert compare(_grade(lab, key)) == {"Q-A": 220}


@pytest.mark.parametrize("defect", ["missing", "uppercase", "wrong", "plan"])
def test_resealed_joint_packet_cannot_mix_arms_or_replace_a_receipt(lab, defect):
    retry(lab)
    source.publish(lab, "coach", source.V2)
    key = build(lab, "base,coach")
    control, treatment = sorted(key.values(), key=lambda item: item["tag"])
    if defect == "plan":
        for link in key.values():
            del link["plan_sha256"]
    elif defect == "missing":
        del control[FIELD]
    elif defect == "uppercase":
        control[FIELD] = "A" * 64
    else:
        control[FIELD] = treatment[FIELD]
    seal = packet_id(key)
    for link in key.values():
        link["packet_id"] = seal
    write(lab / "blind/blind_key.json", key)
    path = _grade(lab, key)
    with pytest.raises(ValueError):
        compare(path)


@pytest.mark.parametrize("defect", ["unknown-plan", "missing-hash", "receipt", "amount", "incomplete"])
def test_opt_in_rejects_incomplete_or_inconsistent_evidence_before_writing_any_packet(lab, defect):
    answer = {"usage_incomplete": True} if defect == "incomplete" else {}
    if defect == "amount":
        answer["total_tokens"] = 221
    journal, failed = retry(lab, answer=answer, with_hash=defect != "missing-hash")
    if defect == "unknown-plan":
        config = read(journal.manifest)
        del config["planned_repeats"]
        write(journal.manifest, config)
    elif defect == "receipt":
        (success,) = (p for p in journal.starts.glob("*.json") if p != failed)
        write(success, {**read(success), "total_tokens": 17})
    source.publish(lab, "coach", source.V2)
    tags = "coach,base"
    ordinary = build(lab, tags, bind=False, out="unbound")
    assert all(FIELD not in link for link in ordinary.values())
    with pytest.raises(SystemExit) as stop:
        build(lab, tags)
    assert stop.value.code == 2 and not (lab / "blind").exists()


def test_consistent_partial_final_usage_remains_unknown(lab):
    partial = {"usage_incomplete": True}
    retry(lab, answer=partial, row=partial)
    assert compare(_grade(lab, build(lab))) == {"Q-A": None}


def test_zero_token_success_does_not_erase_an_unsettled_earlier_reservation(lab):
    zero = {"total_tokens": 0}
    journal, reserved = retry(lab, answer=zero, row=zero, interrupted=True)
    key = build(lab)
    records = {p.stem: read(p) for p in journal.starts.glob("*.json")}
    assert records[reserved.stem]["state"] == "reserved"
    assert key["Q-A"][FIELD] == digest(records)
    assert compare(_grade(lab, key)) == {"Q-A": 0}
