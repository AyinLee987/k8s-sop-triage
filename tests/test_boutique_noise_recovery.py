"""Crash recovery for noise selection, using only local fake pilot results."""

import json

import pytest
import test_batch_plan

from scripts import holmes_batch as batch
from triage.batch_journal import Journal
from triage.boutique_noise import VERSION, VERSION_FIELD
from triage.grading import digest

lab = test_batch_plan.lab


@pytest.fixture
def shop(lab, monkeypatch):
    monkeypatch.setattr(
        batch,
        "load_scenarios",
        lambda **_: [{"id": sid, "app": "boutique", "answer": {}} for sid in ("X", "Y")],
    )
    return lab


def save(path, data):
    path.write_text(json.dumps(data) + "\n", encoding="utf8")


def old_plan(journal):
    original = test_batch_plan.config(journal)
    assert original["plan"].pop(VERSION_FIELD) == VERSION
    save(journal.manifest, original)
    return original


def interrupt(shop, monkeypatch, *args, ready=False):
    run, journal, _, _ = shop
    original = Journal.stage

    def stop(*pos, **kwargs):
        if ready:
            original(*pos, **kwargs)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(Journal, "stage" if ready else "reserve", stop)
        with pytest.raises(KeyboardInterrupt):
            run("--noise", "random", "--max-starts", "2", *args)
    return journal.directory / "ready-1.json"


def test_original_incompatible_draw_does_not_silently_switch_candidates(shop, monkeypatch):
    run, journal, calls, _ = shop
    interrupt(shop, monkeypatch)
    before = old_plan(journal)
    assert "unrelated_rollout" in batch.pick_noise("random", "X", 1)
    assert "unrelated_rollout" not in batch.pick_noise("random", "X", 1, boutique=True)
    with pytest.raises(SystemExit, match="original noise draw"):
        run("--noise", "random", "--max-starts", "9", "--repeats", "2")
    assert not calls and test_batch_plan.config(journal) == before
    assert not list(journal.starts.glob("*.json"))


def test_original_compatible_draw_keeps_the_old_candidates(shop, monkeypatch):
    run, journal, calls, _ = shop
    interrupt(shop, monkeypatch, "--scenarios", "Y")
    old_plan(journal)
    received = []
    original = batch.boutique_noise.choose

    def track(*args, boutique):
        result = original(*args, boutique=boutique)
        received.append((boutique, result))
        return result

    monkeypatch.setattr(batch.boutique_noise, "choose", track)
    assert run("--noise", "random", "--scenarios", "Y") == 0
    assert received == [(False, ["old_oomkill"])]
    assert VERSION_FIELD not in test_batch_plan.config(journal)["plan"]
    assert calls == ["Y-r1.json"]


@pytest.mark.parametrize("more", [False, True])
def test_already_paid_historical_answer_is_published_even_if_another_draw_is_invalid(shop, monkeypatch, more):
    run, journal, calls, summary = shop
    args = ("--scenarios", "Y,X" if more else "X")
    pending = interrupt(shop, monkeypatch, *args, ready=True)
    before = old_plan(journal)
    saved = json.loads(pending.read_bytes())
    row = saved["row"]
    row.pop(VERSION_FIELD)
    row["noise"] = batch.pick_noise("random", row["scenario"], row["repeat"])
    saved["row_sha256"] = digest(row)
    save(pending, saved)
    if more:
        with pytest.raises(SystemExit, match="original noise draw"):
            run("--noise", "random", "--max-starts", "8", "--repeats", "3", *args)
    else:
        assert run("--noise", "random", *args) == 0
        assert run("--noise", "random", *args) == 0
    assert test_batch_plan.config(journal) == before
    assert not pending.exists() and len(calls) == 1
    assert json.loads((journal.directory.parent / "runs.jsonl").read_bytes()) == row
    assert ("1/2 planned runs" if more else "1/1 planned runs") in summary()


@pytest.mark.parametrize("stage", [True, False])
@pytest.mark.parametrize("damage", ["noise", "revision", "missing", "plan"])
def test_inconsistent_draw_blocks_publication_and_limit_changes(shop, monkeypatch, stage, damage):
    run, journal, calls, _ = shop
    if stage:
        path = interrupt(shop, monkeypatch, ready=True)
    else:
        assert run("--noise", "random", "--max-starts", "2") == 0
        path = journal.directory.parent / "runs.jsonl"
    saved = json.loads(path.read_bytes())
    row = saved["row"] if stage else saved
    assert row["noise"] == batch.pick_noise("random", "X", 1, boutique=True)
    if damage == "noise":
        row["noise"] = ["failing_job"]
    elif damage == "revision":
        row[VERSION_FIELD] = "other"
    elif damage == "missing":
        row.pop(VERSION_FIELD)
    else:
        old_plan(journal)
    if stage:
        saved["row_sha256"] = digest(row)
    save(path, saved)
    before = journal.manifest.read_bytes()
    with pytest.raises(SystemExit, match="inconsistent noise selection"):
        run("--noise", "random", "--max-starts", "9", "--repeats", "2")
    assert journal.manifest.read_bytes() == before
    assert len(calls) == 1 and json.loads(path.read_bytes()) == saved
    assert not stage or not (journal.directory.parent / "X-r1.json").exists()
