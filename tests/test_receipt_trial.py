"""The operator runs in a fresh directory. Never read a real order or the case bank."""

from __future__ import annotations

import json

import pytest
from test_receipt_cases import sample_capture

from experiments.business.receipt_cases import compose
from scripts import receipt_trial as trial


@pytest.fixture
def suite(tmp_path):
    root = tmp_path / "challenge"
    tasks, pages, keys = compose(sample_capture(), 842105)
    trial.stage(root, tasks, pages, keys, 842105)
    return root, pages, keys


def _session(suite):
    root, _, _ = suite
    arena = root / "arena"
    brief = trial.begin(arena, "reader-8")
    assert set(brief) == {"limit", "tasks", "prompt"}
    assert sorted(brief["tasks"]) == list(trial.IDS)
    assert "R01" not in str(brief)
    return arena


def test_no_hidden_key_needed_for_any_lookup_or_revision(suite, tmp_path):
    root, pages, key = suite
    arena = _session(suite)
    private = root / "local" / "key.json"
    private.rename(tmp_path / "hidden")
    visible = trial.ask(arena, "reader-8", ["journal"])
    assert visible == {t: v["journal"] for t, v in pages.items()}
    rpc = trial.ask(arena, "reader-8", ["rpc"])
    assert rpc == {t: v["rpc"] for t, v in pages.items()}
    coverage = trial.ask(arena, "reader-8", [t + "=coverage:" + rpc[t]["slot"] for t in trial.IDS])
    assert set(coverage) == set(trial.IDS)
    _, _, _, history, _ = trial._resume(arena, "reader-8")
    # Hand the reviewer an entirely blank submission. No answer key is present.
    answers = {t: [None, None, None] for t in trial.IDS}
    records = trial.corrections(pages, history, answers)
    for t in trial.IDS:
        assert records[t]["closed"]["status"] == "supported_revision"
        assert records[t]["closed"]["added"] == []
        assert records[t]["closed"]["answer"] == [key[t]["slot"], key[t]["failure"], key[t]["posted"]]
    (tmp_path / "hidden").rename(private)
    totals = trial.score(root, "reader-8", answers, tmp_path / "out")["totals"]
    assert totals["original"]["accepted"] == 0
    assert totals["closed"]["accepted"] == 12
    assert totals["closed"]["queries"] == 36 and totals["closed"]["additional_lookups"] == 0
    with pytest.raises(FileExistsError):
        trial.score(root, "reader-8", answers, tmp_path / "out")


def test_queries_atomic_bound_to_visible_window_and_previous_steps(suite):
    arena = _session(suite)
    reader = "reader-8"
    with pytest.raises(FileExistsError):
        trial.begin(arena, reader)
    with pytest.raises(ValueError):
        trial.begin(arena, "../../output")
    for args in (["T01=journal", "T01=rpc"], ["T01=coverage:000001"], ["T01=rpc", "T13=journal"], ["T02=123"]):
        with pytest.raises(ValueError):
            trial.ask(arena, reader, args)
    assert trial._resume(arena, reader)[-1] == 0
    first = trial.ask(arena, reader, ["T01=rpc", "T02=journal"])
    with pytest.raises(ValueError, match="seen"):
        trial.ask(arena, reader, ["T01=rpc", "T02=coverage:" + first["T01"]["slot"]])
    trial.ask(arena, reader, ["T01=coverage:" + first["T01"]["slot"]])
    trial.ask(arena, reader, ["T01=journal"])
    with pytest.raises(ValueError, match="budget"):
        trial.ask(arena, reader, ["T02=rpc", "T01=rpc"])
    *_, history, count = trial._resume(arena, reader)
    assert (len(history["T01"]), len(history["T02"]), count) == (3, 1, 3)
    assert all(not h for t, h in history.items() if t not in ("T01", "T02"))


@pytest.mark.parametrize("damage", ["move", "tamper", "batch", "extra", "ticket", "missing-op"])
def test_damaged_history_cannot_be_scored(suite, tmp_path, damage):
    root, _, _ = suite
    arena = _session(suite)
    name = "reader-8"
    trial.ask(arena, name, ["rpc"])
    trial.ask(arena, name, ["journal"])
    step = arena / name / "step-01.json"
    before = trial._read(step)
    if damage == "move":
        step.rename(step.with_name("step-04.json"))
    if damage in ("ticket", "tamper", "missing-op"):
        if damage == "ticket":
            before["reader"] = "reader-7"
        elif damage == "missing-op":
            before["results"]["T01"]["op"] = "do not execute"
        else:
            before["results"]["T01"]["reply"]["slot"] = "changed"
        step.write_text(json.dumps(before))
    if damage == "batch":
        data = trial._read(arena / "pages.json")
        data["T01"]["rpc"]["slot"] = "changed"
        (arena / "pages.json").write_text(json.dumps(data))
    if damage == "extra":
        (arena / name / "replay.json").write_text("{}")
    with pytest.raises(ValueError):
        trial.score(root, name, {t: [None, None, None] for t in trial.IDS}, tmp_path / "unscored")
    assert not (tmp_path / "unscored").exists()


def test_incomplete_return_or_overwrite_refused(suite, tmp_path):
    root, pages, keys = suite
    arena = _session(suite)
    with pytest.raises(ValueError):
        trial.score(root, "reader-8", {}, tmp_path / "unscored")
    with pytest.raises(FileExistsError):
        trial.stage(root, keys, pages, keys, 1)
    path = tmp_path / "duplicate.json"
    path.write_text('{"T01":true,"T01":false}')
    with pytest.raises(ValueError):
        trial._read(path)
    assert arena.exists()


def test_unknown_pairs_do_not_reward_lucky_guesses(suite):
    _, pages, keys = suite
    for t, key in keys.items():
        if key["posted"] is not None:
            continue
        rows, answer = trial._investigate(lambda op, page=pages[t]: trial._lookup(page, op), "reference")
        assert trial.grade(key, rows, answer)["accepted"]
        assert not trial.grade(key, rows[:-1], answer)["accepted"]
        answer[-1] = key["actual"]
        counts = trial.grade(key, rows, answer)
        assert counts["lucky_guess"] and not counts["accepted"] and counts["unsupported_binary"]


def test_control_results_and_preventive_cost(suite, tmp_path):
    root, pages, _ = suite
    out = tmp_path / "results"
    report = trial.controls(root, out)
    assert report == (out / "report.md").read_text(encoding="utf8")
    summaries = trial._read(out / "summary.json")
    for summary in summaries.values():
        for arm in summary["totals"].values():
            assert arm["queries"] <= 36
        assert summary["totals"]["recovery"]["accepted"] == summary["totals"]["guard"]["accepted"] == 12
        assert not summary["changes"]["guard_lost"]
    assert summaries["declined"]["totals"]["original"]["lucky_guess"] == 2
    assert summaries["declined"]["totals"]["closed"]["accepted"] == 12
    assert summaries["repeat"]["totals"]["branch"]["accepted"] == 6
    assert summaries["repeat"]["totals"]["recovery"]["additional_lookups"] == 12
    assert summaries["repeat"]["totals"]["guard"]["additional_lookups"] == 18
    assert summaries["repeat"]["totals"]["guard"]["redirect_on_success"] == 6
    assert summaries["repeat"]["totals"]["guard"]["queries"] == 30
    assert summaries["neighbor"]["totals"]["branch"]["additional_lookups"] == 6
    assert trial._read(root / "arena" / "pages.json") == pages
