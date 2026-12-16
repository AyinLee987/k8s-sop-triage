"""Only temporary dispatch receipts. No answer artifacts, locks or child processes."""

import json
from copy import deepcopy
from pathlib import Path

import pytest

from triage.batch_journal import Journal
from triage.grading import coverage_config, digest
from triage.grading_usage import snapshot

JOB = ("Q", 1)
RESERVED = object()


def _write(path, value):
    path.write_text(json.dumps(value), encoding="utf8")


def _batch(root, prior=(7, 8), *, total=12, incomplete=False, more=False):
    """Use real reservations and finish receipts, supplying a synthetic final index."""
    folder = root / "results/holmes_batch/unit"
    journal = Journal(folder)
    journal.directory.mkdir(parents=True)
    ids, repeats = (["Q", "R"], 2) if more else (["Q"], 1)
    journal.configure({"ids": ids, "shards": 1}, [], None, planned_repeats=repeats)
    rows = []
    for sid in ids:
        for rep in range(1, repeats + 1):
            job = sid, rep
            earlier = prior if job == JOB else ()
            for i, counter in enumerate(earlier):
                ticket = journal.reserve(job, "previous-cluster", retry=i > 0)
                if counter is not RESERVED:
                    failure = {
                        "scenario": sid,
                        "repeat": rep,
                        "exit": 1,
                        "error": "pilot_exit",
                        "total_tokens": counter,
                    }
                    journal.finish(ticket, failure)
            ticket = journal.reserve(job, "current-cluster", retry=bool(earlier))
            row = {
                "scenario": sid,
                "repeat": rep,
                "cluster": "current-cluster",
                "exit": 0,
                "dispatch": ticket,
                "answer_file": f"results/holmes_batch/unit/{sid}-r{rep}.json",
                "answer_sha256": digest([sid, rep]),
                "total_tokens": total if job == JOB else 30 + rep,
            }
            if incomplete and job == JOB:
                row["usage_incomplete"] = True
            journal.finish(ticket, row, row["answer_sha256"])
            rows.append(row)
    config = coverage_config(folder, rows)
    assert config is not None
    return folder, rows, config


def _receipts(folder):
    return {p.stem: json.loads(p.read_bytes()) for p in Journal(folder).starts.glob("*.json")}


def test_retry_totals_are_per_job_and_never_reopen_answers_or_write_locks(tmp_path, monkeypatch):
    folder, rows, config = _batch(tmp_path, more=True)
    rows.reverse()
    original = deepcopy((rows, config))
    records = _receipts(folder)
    journal = Journal(folder)
    opened = Path.open

    def read_only(path, mode="r", *args, **kwargs):
        assert mode in ("r", "rb") and (path == journal.manifest or path.parent == journal.starts)
        return opened(path, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", read_only)
        usage = snapshot(folder, rows, config)
    assert (rows, config) == original and _receipts(folder) == records
    assert not list(journal.directory.glob("*.lock"))
    assert set(usage) == {("Q", 1), ("Q", 2), ("R", 1), ("R", 2)}
    for job, item in usage.items():
        own = {t: r for t, r in records.items() if (r["scenario"], r["repeat"]) == job}
        assert item == {
            "usage_sha256": digest(own),
            "attempts": 3 if job == JOB else 1,
            "failed": 2 if job == JOB else 0,
            "reserved": 0,
            "missing": 0,
            "partial": 2 if job == JOB else 0,
            "known_tokens": 27 if job == JOB else 30 + job[1],
        }


@pytest.mark.parametrize(
    "prior,total,incomplete,missing,partial,known",
    [
        ((RESERVED,), 4, True, 1, 1, 4),
        ((None, RESERVED), None, True, 3, 0, None),
        ((0, None, RESERVED), 0, False, 2, 1, 0),
        ((), 0, False, 0, 0, 0),
        ((7,), None, True, 1, 1, 7),
    ],
)
def test_missing_counters_are_separate_from_partial_and_zero(
    tmp_path, prior, total, incomplete, missing, partial, known
):
    folder, rows, config = _batch(tmp_path, prior, total=total, incomplete=incomplete)
    item = snapshot(folder, rows, config)[JOB]
    assert item["attempts"] == len(prior) + 1
    assert item["reserved"] == prior.count(RESERVED)
    assert item["failed"] == len(prior) - prior.count(RESERVED)
    assert (item["missing"], item["partial"], item["known_tokens"]) == (missing, partial, known)
    assert item["usage_sha256"] == digest(_receipts(folder))


def test_omitted_failure_counter_and_explicit_null_have_different_receipts(tmp_path):
    folder, rows, config = _batch(tmp_path, [None])
    before = snapshot(folder, rows, config)[JOB]
    ticket, failed = next((t, r) for t, r in _receipts(folder).items() if r["state"] == "failed")
    del failed["total_tokens"]
    _write(Journal(folder).starts / f"{ticket}.json", failed)
    after = snapshot(folder, rows, config)[JOB]
    assert before.pop("usage_sha256") != after.pop("usage_sha256")
    assert before == after and after["missing"] == 1 and after["known_tokens"] == 12


def test_equal_total_does_not_hide_changed_receipts(tmp_path):
    folder, rows, config = _batch(tmp_path)
    before = snapshot(folder, rows, config)[JOB]
    for ticket, rec in _receipts(folder).items():
        if rec["state"] == "failed":
            rec["total_tokens"] = 15 - rec["total_tokens"]
            _write(Journal(folder).starts / f"{ticket}.json", rec)
    after = snapshot(folder, rows, config)[JOB]
    assert before.pop("usage_sha256") != after.pop("usage_sha256")
    assert before == after and after["known_tokens"] == 27


@pytest.mark.parametrize("value", [False, True, -1, 0.5, "7", 2**63])
def test_unindexed_failed_receipt_still_requires_an_integer_counter(tmp_path, value):
    folder, rows, config = _batch(tmp_path, [value])
    with pytest.raises(ValueError):
        snapshot(folder, rows, config)


def test_reserved_ticket_cannot_supply_an_invented_amount(tmp_path):
    folder, rows, config = _batch(tmp_path, [RESERVED])
    ticket, receipt = next((t, r) for t, r in _receipts(folder).items() if r["state"] == "reserved")
    _write(Journal(folder).starts / f"{ticket}.json", dict(receipt, total_tokens=0))
    with pytest.raises(ValueError):
        snapshot(folder, rows, config)


@pytest.mark.parametrize("change", ["failure", "plan", "ready"])
def test_snapshot_rejects_a_change_during_inspection(tmp_path, monkeypatch, change):
    folder, rows, config = _batch(tmp_path, [7])
    read = Journal._records
    changed = False

    def replace_after_read(journal, expected):
        nonlocal changed
        records = read(journal, expected)
        if not changed:
            changed = True
            if change == "failure":
                ticket, failed = next((t, r) for t, r in records.items() if r["state"] == "failed")
                _write(journal.starts / f"{ticket}.json", dict(failed, total_tokens=8))
            elif change == "plan":
                _write(journal.manifest, dict(config, planned_repeats=2))
            else:
                _write(journal.directory / "ready-1.json", {})
        return records

    monkeypatch.setattr(Journal, "_records", replace_after_read)
    with pytest.raises(ValueError):
        snapshot(folder, rows, config)
    assert changed


@pytest.mark.parametrize(
    "damage",
    [
        "missing_failure",
        "unregistered",
        "wrong_job",
        "wrong_cluster",
        "duplicate_success",
        "no_success",
        "wrong_total",
        "wrong_answer",
        "wrong_row",
        "changed_plan",
        "ready",
    ],
)
def test_invalid_or_pending_journal_cannot_be_sealed(tmp_path, monkeypatch, damage):
    folder, rows, config = _batch(tmp_path, [7])
    journal = Journal(folder)
    records = _receipts(folder)
    ticket = rows[0]["dispatch"]
    success = records[ticket]
    failed = next(t for t in records if t != ticket)
    first = journal.starts / f"{failed}.json"
    if damage == "missing_failure":
        first.unlink()
    elif damage == "unregistered":
        _write(journal.starts / ("0" * 32 + ".json"), records[failed])
    elif damage == "wrong_job":
        _write(first, dict(records[failed], repeat=2))
    elif damage == "wrong_cluster":
        _write(first, dict(records[failed], cluster="current-cluster"))
    elif damage == "duplicate_success":
        _write(first, dict(success, cluster="previous-cluster"))
    elif damage == "changed_plan":
        _write(journal.manifest, dict(config, plan=dict(config["plan"], max_steps=99)))
    elif damage == "ready":
        _write(journal.directory / "ready-1.json", {})
        monkeypatch.setattr(Journal, "_publication", lambda *a: pytest.fail("opened pending publication"))
    else:
        change = {
            "no_success": {"state": "failed"},
            "wrong_total": {"total_tokens": 13},
            "wrong_answer": {"sha256": "a" * 64},
            "wrong_row": {"row_sha256": "a" * 64},
        }[damage]
        _write(journal.starts / f"{ticket}.json", success | change)
    with pytest.raises(ValueError):
        snapshot(folder, rows, config)
