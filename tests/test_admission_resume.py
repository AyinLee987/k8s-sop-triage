"""The complete admission CLI in a temporary repo with a synthetic pilot process."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import admission as ad
from triage import lifecycle, traffic_scope
from triage.batch_journal import Journal


@pytest.fixture
def batch(tmp_path, monkeypatch):
    import holmes_batch

    folder = tmp_path / "results/admission/test"
    lib = tmp_path / "library"
    # Keep the CLI exercise independent of any learned SOPs.
    for name in ("service-a", "service-b"):
        (lib / name).mkdir(parents=True)
        body = ad.reflect.with_items("# Test", [("E1", "demo", "First"), ("E2", "demo", "Second")])
        (lib / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n\n{body}\n", encoding="utf8")
    monkeypatch.setenv("LLM_MODEL", "synthetic")
    monkeypatch.setenv("ADMIN_CONTEXT", "test")
    monkeypatch.setattr(ad, "REPO", tmp_path)
    monkeypatch.setattr(holmes_batch, "REPO", tmp_path)
    monkeypatch.setattr(
        lifecycle,
        "load_scenarios",
        lambda **_: [
            {"id": "X", "pool": "val"},
            {"id": "Y", "pool": "test"},
            {"id": "Z", "pool": "val", "split": "holdout"},
        ],
    )
    attempts = []
    faults = []

    def process(cmd, **kwargs):
        assert "holmes_pilot.py" in cmd[1] and cmd[2] == "X"
        skills = tmp_path / cmd[cmd.index("--skills") + 1]
        path = Path(cmd[cmd.index("--out") + 1])
        assert path.parent.parent.name == "attempts" and not path.exists()
        attempts.append((path, skills, ad.entries(skills)))
        failure = faults.pop(0) if faults else None
        if failure == "interrupt":
            raise KeyboardInterrupt
        if failure == "edit":
            (lib / "new.txt").write_text("changed", encoding="utf8")
        if failure != "empty":
            reply = {
                "result": "partial" if failure == "length" else "good",
                "total_tokens": 17,
                "finish_reason": "length" if failure == "length" else "stop",
            }
            if lifecycle.load_scenarios()[0].get("app") == "boutique":
                from test_observation_clock import pilot_data

                reply.update(pilot_data(delayed=failure == "wrong_clock"))
            path.write_text(json.dumps(reply), encoding="utf8")
        return SimpleNamespace(returncode=1 if failure == "bad_exit" else 0)

    monkeypatch.setattr(holmes_batch.subprocess, "run", process)

    def cli(*extra, fault=None):
        if fault:
            faults.append(fault)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "admission",
                "run",
                "--tag",
                "test",
                "--lib",
                "library",
                "--scenarios",
                "X",
                "--repeats",
                "2",
                *extra,
            ],
        )
        return ad.main()

    return cli, folder, lib, attempts


def test_resumed_halves_preserve_cost_and_answers(batch):
    cli, folder, lib, attempts = batch
    with pytest.raises(SystemExit, match="limit reached"):
        cli("--max-starts", "1")
    with pytest.raises(SystemExit, match="limit reached"):
        cli()
    assert len(attempts) == 1
    assert cli("--max-starts", "2") == cli() == 0
    assert len(attempts) == 2
    assert "observation_revision" not in json.loads((folder / ".batch/plan.json").read_bytes())["plan"]
    assert not set(attempts[0][2]) & set(attempts[1][2])
    assert sorted(attempts[0][2] + attempts[1][2]) == sorted(ad.entries(lib))
    assert all(not s.exists() for _, s, _ in attempts)
    rows = ad._index(folder / "runs.jsonl")
    assert [r["total_tokens"] for r in rows] == [17, 17]
    assert all(Path(r["answer_file"]).parts[:3] == ("results", "admission", "test") for r in rows)
    (folder / "X-r2.json").write_text("{}", encoding="utf8")
    with pytest.raises(SystemExit, match="answer has changed"):
        cli()


@pytest.mark.parametrize("kind", ["bad_exit", "empty", "length", "interrupt"])
def test_failed_incomplete_or_interrupted_run_stops_and_counts(batch, kind):
    cli, folder, _, attempts = batch
    if kind == "interrupt":
        with pytest.raises(KeyboardInterrupt):
            cli("--max-starts", "2", fault=kind)
    else:
        assert cli("--max-starts", "2", fault=kind) == 1
        (row,) = ad._index(folder / "runs.jsonl")
        assert row["error"]
        if kind != "empty":
            assert row["total_tokens"] == 17
        if kind == "length":
            assert row["error"] == "incomplete_answer"
    assert not (folder / "X-r1.json").exists() and len(attempts) == 1
    with pytest.raises(SystemExit, match="retry-failed"):
        cli()
    with pytest.raises(SystemExit, match="limit reached"):
        cli("--retry-failed")
    assert cli("--max-starts", "3") == 0
    assert len(attempts) == len(set(path for path, _, _ in attempts)) == 3
    assert len(list((folder / ".batch/starts").glob("*.json"))) == 3


def test_recover_saved_result_without_paying_again(batch, monkeypatch):
    cli, folder, _, attempts = batch
    original = Journal.stage

    def crash(self, *args):
        original(self, *args)
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(Journal, "stage", crash)
        with pytest.raises(KeyboardInterrupt):
            cli()
    assert (folder / ".batch/ready-1.json").is_file()
    assert cli() == 0 and len(attempts) == 2


def test_different_settings_and_changes_to_library(batch):
    cli, _, _, attempts = batch
    assert cli(fault="edit") == 0
    with pytest.raises(SystemExit, match="parameters changed"):
        cli("--repeats", "3")
    assert len(attempts) == 2


def test_no_overwrite_of_old_answer_or_subset(batch):
    cli, folder, lib, attempts = batch
    folder.mkdir(parents=True)
    target = folder / "X-r2.json"
    target.write_text("earlier answer", encoding="utf8")
    with pytest.raises(SystemExit, match="unaccounted"):
        cli()
    with pytest.raises(SystemExit, match="fresh"):
        ad.write_subset(lib, set(), folder)
    assert not attempts and target.read_text(encoding="utf8") == "earlier answer"


def test_no_concurrent_attempt_in_same_tag(batch):
    cli, folder, _, attempts = batch
    with Journal(folder, family="admission").exclusive(1):
        with pytest.raises(SystemExit, match="already running"):
            cli()
    assert not attempts


@pytest.mark.parametrize("items", ["X,X", "X,Y", "X,Z", "X,UNKNOWN", ""])
def test_whole_plan_checked_before_first_run(batch, items):
    cli, _, _, attempts = batch
    with pytest.raises(SystemExit):
        cli("--scenarios", items)
    assert not attempts


def test_effects_rejects_ungraded_errors_and_strings(batch, monkeypatch):
    cli, folder, _, _ = batch
    assert cli(fault="bad_exit") == 1
    file = folder / "grade.json"

    def score(payload):
        file.write_text(payload, encoding="utf8")
        monkeypatch.setattr(sys, "argv", ["admission", "effects", "--tag", "test", "--grades", str(file)])
        return ad.main()

    with pytest.raises(SystemExit):
        score('{"X":{"1":true}}')
    assert cli("--retry-failed") == 0
    for payload in ['{"X":{"1":"false"}}', '{"X":{"1":null}}', '{"X":{"01":true}}', '{"X":{"3":true}}']:
        with pytest.raises(SystemExit):
            score(payload)
    with pytest.raises(ValueError):
        score('{"X":{"1":true,"1":false}}')
    assert score('{"X":{"1":true,"2":false}}') == 0
    assert all(abs(row["effect"]) == 1 for row in json.loads((folder / "effects.json").read_bytes())["rows"])


def test_retry_cannot_create_a_new_plan_or_increase_unrelated_cap(batch):
    cli, folder, _, attempts = batch
    with pytest.raises(SystemExit):
        cli("--retry-failed", "--tag", "typo")
    assert not attempts
    assert cli("--max-starts", "2") == 0
    with pytest.raises(SystemExit, match="no failed"):
        cli("--retry-failed", "--max-starts", "3", "--repeats", "3")
    with pytest.raises(SystemExit, match="limit reached"):
        cli("--repeats", "3")
    assert len(attempts) == 2


def test_scoring_detects_swapped_half_assignment(batch, monkeypatch):
    cli, folder, _, _ = batch
    assert cli() == 0
    path = folder / "runs.jsonl"
    a, b = ad._index(path)
    a["entries_present"], b["entries_present"] = b["entries_present"], a["entries_present"]
    path.write_text(json.dumps(a) + "\n" + json.dumps(b), encoding="utf8")
    grades = folder / "labels.json"
    grades.write_text('{"X":{"1":true,"2":false}}', encoding="utf8")
    monkeypatch.setattr(sys, "argv", ["admission", "effects", "--tag", "test", "--grades", str(grades)])
    with pytest.raises(SystemExit, match="receipt"):
        ad.main()
    assert not (folder / "effects.json").exists()


@pytest.mark.parametrize(
    ("field", "version"),
    [
        ("traffic_scope", traffic_scope.CURRENT),
        ("summary_revision", traffic_scope.SUMMARY_REVISION),
        ("observation_revision", traffic_scope.OBSERVATION_REVISION),
    ],
)
def test_changed_boutique_scope_blocks_second_half_before_reserving(batch, monkeypatch, field, version):
    cli, folder, _, attempts = batch
    monkeypatch.setattr(lifecycle, "load_scenarios", lambda **_: [{"id": "X", "pool": "val", "app": "boutique"}])
    with pytest.raises(SystemExit, match="limit reached"):
        cli("--max-starts", "1")
    journal = Journal(folder, family="admission")
    old = json.loads(journal.manifest.read_bytes())
    assert old["plan"].pop(field) == version
    journal.manifest.write_text(json.dumps(old), encoding="utf8")
    with pytest.raises(SystemExit, match="parameters changed"):
        cli("--max-starts", "2")
    assert json.loads(journal.manifest.read_bytes()) == old and len(attempts) == 1
    # Independent analysis can still inspect historical artifacts without
    # registering a new plan, reserving starts or re-running the pilot.
    journal.inspect(ad._index(folder / "runs.jsonl"))
    assert json.loads(journal.manifest.read_bytes()) == old and len(attempts) == 1


def test_wrong_pilot_clock_charges_one_attempt_without_grading_or_advancing(batch, monkeypatch):
    cli, folder, _, attempts = batch
    monkeypatch.setattr(lifecycle, "load_scenarios", lambda **_: [{"id": "X", "pool": "val", "app": "boutique"}])
    assert cli(fault="wrong_clock") == 1
    row, = ad._index(folder / "runs.jsonl")
    assert row["error"] == "unexpected_observation" and row["total_tokens"] == 17
    assert len(attempts) == 1 and attempts[0][0].is_file()
    assert not (folder / "X-r1.json").exists()


def test_admission_rejects_changed_delay_before_second_half(batch, monkeypatch):
    cli, folder, _, attempts = batch
    case = {"id": "X", "pool": "val", "app": "boutique"}
    monkeypatch.setattr(lifecycle, "load_scenarios", lambda **_: [case])
    with pytest.raises(SystemExit, match="limit reached"):
        cli("--max-starts", "1")
    journal = Journal(folder, family="admission")
    saved = journal.manifest.read_bytes()
    assert json.loads(saved)["plan"]["investigate_after_s"] == {"X": 0}
    case["investigate_after_s"] = 600
    with pytest.raises(SystemExit, match="parameters changed"):
        cli("--max-starts", "2")
    assert len(attempts) == 1 and journal.manifest.read_bytes() == saved
