"""Logical batch coverage is independent of the number of pilot starts."""

import json
import sys

import pytest

from scripts import holmes_batch as batch
from triage import traffic_scope
from triage.batch_journal import Journal


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setattr(batch, "REPO", tmp_path)
    monkeypatch.setenv("ADMIN_CONTEXT", "test")
    monkeypatch.setenv("LLM_MODEL", "test")
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [{"id": s, "answer": {}} for s in ("X", "Y")])
    monkeypatch.setattr(batch, "grade", lambda *_: {"auto_correct": False})
    calls = []

    def launch(*args, fail=False):
        def run(sid, out, *_, **kwargs):
            calls.append(out.name)
            if fail:
                return dict(scenario=sid, exit=1, error="pilot_exit", wall_s=1)
            out.write_text('{"result":"synthetic"}', encoding="utf8")
            return dict(scenario=sid, exit=0, wall_s=1, tool_calls=0)

        monkeypatch.setattr(batch, "run_one", run)
        monkeypatch.setattr(sys, "argv", ["batch", "--tag", "unit", "--scenarios", "X", "--repeats", "1", *args])
        return batch.main()

    folder = tmp_path / "results/holmes_batch/unit"
    return launch, Journal(folder), calls, lambda: (folder / "summary.md").read_text(encoding="utf8")


def config(journal):
    return json.loads(journal.manifest.read_bytes())


@pytest.mark.parametrize("cap", [(), ("--max-starts", "1")])
def test_larger_target_without_a_budget_increase_and_shorter_resume(lab, cap):
    run, journal, calls, summary = lab
    assert run("--max-starts", "1") == 0
    with pytest.raises(SystemExit, match="limit reached"):
        run("--repeats", "3", *cap)
    plan = config(journal)
    assert plan["planned_repeats"] == 3 and plan["max_starts"] == 1
    assert "planned_repeats" not in plan["plan"] and "prior_plan_unknown" not in plan
    assert "observation_revision" not in plan["plan"]  # No Boutique monitor.
    assert "1/3 planned runs" in summary()
    assert run("--max-starts", "3") == 0
    assert config(journal)["planned_repeats"] == 3 and calls == ["X-r1.json"]
    assert run("--repeats", "3") == 0
    assert calls == ["X-r1.json", "X-r2.json", "X-r3.json"] and "3/3 planned runs" in summary()


def test_shard_completion_does_not_imply_batch_completion(lab):
    run, _, calls, summary = lab
    assert run("--scenarios", "X,Y", "--shard", "2/2") == 0
    assert calls == ["X-r1.json"] and "1/2 planned runs" in summary()
    assert run("--scenarios", "X,Y", "--shard", "1/2") == 0
    assert calls == ["X-r1.json", "Y-r1.json"] and "2/2 planned runs" in summary()


def test_retry_replaces_a_failure_without_counting_an_extra_job(lab):
    run, journal, calls, summary = lab
    assert run("--max-starts", "1", fail=True) == 1
    assert "0/1 planned runs" in summary()
    assert run("--max-starts", "2", "--retry-failed") == 0
    assert len(config(journal)["tickets"]) == len(calls) == 2
    assert "1/1 planned runs" in summary()


def test_bad_retry_or_limit_or_plan_cannot_extend_the_goal(lab):
    run, journal, calls, _ = lab
    assert run("--max-starts", "2") == 0
    snapshot = journal.manifest.read_bytes()
    for args in [("--max-starts", "1"), ("--retry-failed", "--max-starts", "3"), ("--max-steps", "1")]:
        with pytest.raises(SystemExit):
            run("--repeats", "3", *args)
        assert journal.manifest.read_bytes() == snapshot
    assert len(calls) == 1


def test_pending_later_repeat_cannot_be_dropped_while_raising_the_cap(lab, monkeypatch):
    run, journal, calls, _ = lab
    stage = Journal.stage

    def stop_after_second(self, shard, row, answer):
        stage(self, shard, row, answer)
        if row["repeat"] == 2:
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(Journal, "stage", stop_after_second)
        with pytest.raises(KeyboardInterrupt):
            run("--repeats", "2", "--max-starts", "2")
    before = journal.manifest.read_bytes()
    with pytest.raises((SystemExit, ValueError), match="pending"):
        run("--max-starts", "3")
    assert journal.manifest.read_bytes() == before
    assert run("--repeats", "2") == 0 and len(calls) == 2


def test_prior_target_is_unknown_even_after_a_successful_resume(lab):
    run, journal, _, summary = lab
    assert run("--max-starts", "2") == 0
    old = config(journal)
    old.pop("planned_repeats")
    journal.manifest.write_text(json.dumps(old), encoding="utf8")
    journal.reserve(("X", 2), "test", False)  # No row yet, but a second repeat was previously attempted.
    assert run() == 0
    saved = config(journal)
    assert saved["planned_repeats"] == 2 and saved["prior_plan_unknown"] is True
    assert "1/2 planned runs" in summary() and "original repeat target is unknown" in summary()
    assert run("--repeats", "2", "--retry-failed", "--max-starts", "3") == 0
    assert "2/2 planned runs" in summary() and config(journal)["prior_plan_unknown"] is True


def test_adopting_old_results_only_establishes_a_lower_bound(lab):
    _, journal, _, _ = lab
    old = [{"scenario": "X", "repeat": 1, "error": "pilot_exit"}]
    with journal.exclusive(1):
        journal.configure({"ids": ["X"]}, old, 3, planned_repeats=2, accept_legacy=True)
    assert config(journal)["prior_plan_unknown"] is True
    assert config(journal)["planned_repeats"] == 2


@pytest.mark.parametrize("value", [0, -1, False, "1", 1.0])
def test_bad_target_cannot_be_written_or_upgraded_silently(lab, value):
    run, journal, calls, _ = lab
    with journal.exclusive(1), pytest.raises(SystemExit):
        journal.configure({"ids": ["X"]}, [], 2, planned_repeats=value)
    assert not journal.manifest.exists()
    assert run("--max-starts", "1") == 0
    corrupt = json.dumps({**config(journal), "planned_repeats": value}).encode()
    journal.manifest.write_bytes(corrupt)
    with pytest.raises(SystemExit):
        run("--max-starts", "2", "--repeats", "2")
    assert journal.manifest.read_bytes() == corrupt and len(calls) == 1


@pytest.mark.parametrize(
    ("field", "version"),
    [
        ("traffic_scope", traffic_scope.CURRENT),
        ("summary_revision", traffic_scope.SUMMARY_REVISION),
        ("observation_revision", traffic_scope.OBSERVATION_REVISION),
    ],
)
def test_boutique_scope_pinned_without_changing_other_plans(lab, monkeypatch, field, version):
    run, journal, calls, _ = lab
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [{"id": "X", "app": "boutique", "answer": {}}])
    assert run() == 0
    saved = config(journal)
    assert saved["plan"].pop(field) == version
    journal.manifest.write_text(json.dumps(saved), encoding="utf8")
    with pytest.raises(SystemExit, match="parameters changed"):
        run("--repeats", "2")
    assert calls == ["X-r1.json"]
    assert config(journal) == saved


def test_changed_observation_cannot_retry_or_replace_a_staged_answer(lab, monkeypatch):
    run, journal, calls, _ = lab
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [{"id": "X", "app": "boutique", "answer": {}}])
    stage = Journal.stage

    def interrupt(*args):
        stage(*args)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(Journal, "stage", interrupt)
        with pytest.raises(KeyboardInterrupt):
            run("--max-starts", "1")
    pending = journal.directory / "ready-1.json"
    original = (journal.manifest.read_bytes(), pending.read_bytes())
    with monkeypatch.context() as patch:
        patch.setattr(traffic_scope, "OBSERVATION_REVISION", "other")
        with pytest.raises(SystemExit, match="parameters changed"):
            run("--retry-failed", "--max-starts", "2")
    assert (journal.manifest.read_bytes(), pending.read_bytes()) == original
    assert run() == 0 and not pending.exists()
    assert calls == ["X-r1.json"]


@pytest.mark.parametrize("version", [None, "other", traffic_scope.OBSERVATION_REVISION])
def test_boutique_legacy_summary_is_readable_but_adoption_requires_matching_poll_policy(
    lab, monkeypatch, capsys, version
):
    run, journal, calls, _ = lab
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [{"id": "X", "app": "boutique", "answer": {}}])
    folder = journal.directory.parent
    folder.mkdir(parents=True)
    from test_observation_clock import pilot_data

    data = pilot_data()
    stats = data["before"]
    if version is not None:
        stats["observation_revision"] = version
    else:
        stats.pop("observation_revision")
    row = {
        "scenario": "X",
        "repeat": 1,
        "exit": 0,
        "wall_s": 1,
        "tool_calls": 0,
        "grade": {"auto_correct": False},
        "answer_file": "results/holmes_batch/unit/X-r1.json",
        "before": stats,
    }
    answer, index = folder / "X-r1.json", folder / "runs.jsonl"
    answer.write_text(json.dumps({"result": "synthetic", **data}), encoding="utf8")
    index.write_text(json.dumps(row) + "\n", encoding="utf8")
    original = (answer.read_bytes(), index.read_bytes())
    assert run() == 0 and "Historical summary only" in capsys.readouterr().out
    assert not journal.manifest.exists() and not calls
    if version == traffic_scope.OBSERVATION_REVISION:
        assert run("--accept-legacy") == 0
        assert config(journal)["plan"]["observation_revision"] == version
    else:
        with pytest.raises(SystemExit, match="observation revision"):
            run("--repeats", "2", "--accept-legacy")
        assert not journal.manifest.exists()
    assert (answer.read_bytes(), index.read_bytes()) == original and not calls


def test_unversioned_boutique_runs_cannot_be_adopted_under_current_scope(lab, monkeypatch):
    run, journal, calls, _ = lab
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [{"id": "X", "app": "boutique", "answer": {}}])
    folder = journal.directory.parent
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "runs.jsonl").write_text('{"scenario":"X","repeat":1,"before":{"requests":35}}\n', encoding="utf8")
    with pytest.raises(SystemExit, match="traffic scope"):
        run("--repeats", "2", "--accept-legacy")
    assert not journal.manifest.exists() and not calls


@pytest.mark.parametrize("bad", ["basis", "answer", "text", "counter"])
def test_cannot_adopt_a_legacy_answer_using_an_unrelated_current_index(lab, monkeypatch, bad):
    from test_observation_clock import pilot_data

    run, journal, calls, _ = lab
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [{"id": "X", "app": "boutique", "answer": {}}])
    folder = journal.directory.parent
    folder.mkdir(parents=True)
    answer, index = folder / "X-r1.json", folder / "runs.jsonl"
    row = {"scenario": "X", "repeat": 1, "exit": 0, "wall_s": 1, "tool_calls": 0,
           "grade": {"auto_correct": False}, "before": pilot_data()["before"],
           "answer_file": "results/holmes_batch/unit/X-r1.json"}
    data = pilot_data(delayed=bad == "answer")
    if bad == "basis":
        data["before"].pop("seconds_basis")
    if bad == "text":
        data["prompt"] = data["prompt"].replace("轮询累计等待", "最近")
    if bad == "counter":
        row["before"]["seconds"] = 60
    index.write_text(json.dumps(row) + "\n", encoding="utf8")
    answer.write_text(json.dumps({"result": "synthetic", **data}), encoding="utf8")
    original = (answer.read_bytes(), index.read_bytes())
    with pytest.raises(SystemExit, match="observation revision"):
        run("--repeats", "2", "--accept-legacy")
    assert not journal.manifest.exists() and not calls
    assert (answer.read_bytes(), index.read_bytes()) == original


@pytest.mark.parametrize("first,second", [(0, 600), (600, 0), (600, 300)])
def test_same_id_cannot_silently_change_delay_when_resuming(lab, monkeypatch, first, second):
    run, journal, calls, _ = lab
    sc = {"id": "X", "app": "boutique", "answer": {}, "investigate_after_s": first}
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [sc])
    assert run() == 0
    saved = config(journal)
    assert saved["plan"]["investigate_after_s"] == {"X": first}
    sc["investigate_after_s"] = second
    with pytest.raises(SystemExit, match="parameters changed"):
        run("--repeats", "2")
    assert calls == ["X-r1.json"] and config(journal) == saved


@pytest.mark.parametrize("value", [-1, True, [], "bad", "Infinity", "NaN", 10**512])
def test_invalid_wait_on_a_later_scenario_cannot_start_an_earlier_job(lab, monkeypatch, value):
    run, journal, calls, _ = lab
    cases = [{"id": "X", "answer": {}}, {"id": "Y", "app": "boutique", "answer": {}, "investigate_after_s": value}]
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: cases)
    with pytest.raises(SystemExit, match="investigate_after_s"):
        run("--scenarios", "X,Y")
    assert not calls and not journal.manifest.exists()
