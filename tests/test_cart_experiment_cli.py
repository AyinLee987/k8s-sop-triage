"""Exercise the learning CLI boundary with synthetic replies and only a temporary journal."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import test_log_assertion_cli as learning
from test_cart_exclusion_retry import sample
from test_cart_experiment import tagged
from test_cart_reply_guards import _page, _pair

from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot
from triage import cart_experiment, cart_feedback, log_feedback

stub_pilot, experiment, trial = learning.stub_pilot, learning.experiment, learning.trial
FLAG = "--cart-feedback"
INNER = "--with-cart-feedback"
MODE = cart_experiment.MODE
COUNT = cart_experiment.COUNT
REV = cart_feedback.MODE


def _read(path):
    return json.loads(path.read_bytes())


def _write(path, data):
    path.write_text(json.dumps(data), encoding="utf8")


@pytest.fixture(autouse=True)
def _isolate(trial, tmp_path, monkeypatch):
    # The shared fixtures replace scenarios, environment, lifecycle, subprocess.run,
    # package checks, observation and grading. Also prevent accidental child processes.
    assert batch.REPO == pilot.REPO == tmp_path and trial.out.is_relative_to(tmp_path)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("unexpected subprocess"))

    ordinary = pilot.holmes_io.run_cli

    def ask(command, env, path):
        if INNER not in command:
            return ordinary(command, env, path)
        trial.asks.append(command)
        return {
            "result": "synthetic",
            "total_tokens": 17,
            "num_llm_calls": 1,
            "messages": [
                {"role": "user", "content": command[command.index("ask") + 1]},
                {"role": "assistant", "content": "synthetic"},
            ],
            "tool_calls": [],
        }

    monkeypatch.setattr(pilot.holmes_io, "run_cli", ask)


@pytest.mark.parametrize("options", [[], ["--prompt", "v4"], ["--log-window-ms"]])
def test_opt_in_forwards_one_private_option_before_ask_and_leaves_prompt_unchanged(trial, options):
    assert trial.invoke(FLAG, *options) == 0, _read(trial.out / "runs.jsonl").get("error")
    assert trial.invoke(FLAG, *options) == 0
    assert trial.lifecycle == ["verify_healthy", "inject", "confirm", "reset"]
    (pilot_command,) = trial.pilots
    (ask,) = trial.asks
    assert pilot_command.count(FLAG) == 1 and INNER not in pilot_command
    expected = [sys.executable, "-I", str(pilot.REPO / "scripts" / "holmes_log_feedback.py")]
    if "--log-window-ms" in options:
        expected.append("--with-window-ms")
    assert ask[: ask.index("ask")] == [*expected, INNER]
    assert ask.count(INNER) == 1 and FLAG not in ask and ask[ask.index("ask") + 1] == trial.original
    plan = _read(trial.out / ".batch/plan.json")["plan"]
    answer = _read(trial.out / "S01-r1.json")
    row = _read(trial.out / "runs.jsonl")
    for record in (plan, answer, row):
        assert record[MODE] == REV
        assert not {"endpoint_feedback_mode", "log_feedback_mode", "endpoint_hint_count"}.intersection(record)
    assert COUNT not in answer and COUNT not in plan
    assert row[COUNT] == 0 and type(row[COUNT]) is int
    assert row["prompt_version"] == answer["prompt_version"] == "v4"
    assert "0 recorded at least one verified hint" in (trial.out / "summary.md").read_text(encoding="utf8")


def test_default_run_remains_unmarked(trial):
    assert trial.invoke() == 0
    assert trial.asks[0][0] == "holmes" and FLAG not in trial.pilots[0]
    assert "Cart feedback" not in (trial.out / "summary.md").read_text(encoding="utf8")
    for record in (
        _read(trial.out / "S01-r1.json"),
        _read(trial.out / "runs.jsonl"),
        _read(trial.out / ".batch/plan.json")["plan"],
    ):
        assert not cart_experiment.marked(record)


@pytest.mark.parametrize(
    "patch,prompt",
    [
        ({"app": "other"}, "v4"),
        ({"bank": 3}, "v4"),
        ({"bank": 5}, "auto"),
        ({"pool": "test"}, "auto"),
        ({"pool": "val"}, "v4"),
        ({"pool": None}, "v4"),
        ({"split": "holdout"}, "auto"),
        ({}, "v2"),
        ({}, "v3"),
    ],
)
def test_both_parsers_reject_nonlearning_cases_even_with_holdout_permission(trial, monkeypatch, patch, prompt):
    trial.scenarios.append({**trial.scenarios[0], "id": "S02", **patch})
    with pytest.raises(SystemExit, match=FLAG):
        trial.invoke(FLAG, "--scenarios", "S01,S02", "--prompt", prompt, "--finalize")
    monkeypatch.setattr(sys, "argv", ["pilot", "S02", FLAG, "--prompt", prompt, "--allow-test"])
    with pytest.raises(SystemExit, match=FLAG):
        pilot.main()
    assert not trial.out.exists() and not trial.lifecycle and not trial.asks and not trial.pilots


@pytest.mark.parametrize("other", ["--accept-legacy", "--log-feedback", "--endpoint-feedback"])
def test_incompatible_options_fail_before_batch_creation(trial, monkeypatch, other):
    with pytest.raises(SystemExit) as exc:
        trial.invoke(FLAG, other)
    assert exc.value.code == 2
    if other != "--accept-legacy":
        monkeypatch.setattr(sys, "argv", ["pilot", "S01", FLAG, other])
        with pytest.raises(SystemExit) as exc:
            pilot.main()
        assert exc.value.code == 2
    assert not trial.out.exists() and not trial.pilots and not trial.lifecycle


@pytest.mark.parametrize("other", ["log_feedback", "endpoint_feedback"])
def test_direct_run_one_cannot_bypass_mutual_exclusion(trial, tmp_path, other):
    with pytest.raises(ValueError):
        batch.run_one("S01", tmp_path / "answer.json", 5, [], cart_feedback=True, **{other: True})
    assert not trial.pilots


@pytest.mark.parametrize("bad", ["launcher", "legacy_logs", "package"])
def test_pilot_rejects_unsupported_runtime_before_lifecycle(trial, monkeypatch, bad):
    if bad == "launcher":
        monkeypatch.setattr(pilot, "HOLMES", "nonstandard")
    elif bad == "legacy_logs":
        pilot.os.environ["USE_LEGACY_KUBERNETES_LOGS"] = "true"
    else:

        def reject():
            raise ValueError("unverified package")

        monkeypatch.setattr(log_feedback, "installed_root", reject)
    monkeypatch.setattr(sys, "argv", ["pilot", "S01", FLAG])
    with pytest.raises(SystemExit, match="standard CLI|pinned"):
        pilot.main()
    assert not trial.lifecycle and not trial.asks


def test_batch_recomputes_cart_hint_count_from_each_receipt_before_indexing(trial, monkeypatch):
    def ask(command, env, path):
        trial.asks.append(command)
        raw = tagged(sample(), _page(*_pair())) if len(trial.asks) == 1 else tagged()
        del raw[MODE]
        raw["messages"].insert(0, {"role": "user", "content": command[command.index("ask") + 1]})
        return raw

    monkeypatch.setattr(pilot.holmes_io, "run_cli", ask)
    assert trial.invoke(FLAG, "--repeats", "2") == trial.invoke(FLAG, "--repeats", "2") == 0
    rows = [json.loads(line) for line in (trial.out / "runs.jsonl").read_text(encoding="utf8").splitlines()]
    assert len(trial.pilots) == len(trial.asks) == 2
    assert [row["cart_hint_count"] for row in rows] == [2, 1]
    summary = (trial.out / "summary.md").read_text(encoding="utf8")
    assert "Cart feedback was enabled on 2" in summary
    assert "2 recorded at least one verified hint" in summary and "3 hints overall" in summary
    for row in rows:
        answer = _read(batch.REPO / row["answer_file"])
        assert answer[MODE] == row[MODE] == REV and COUNT not in answer


@pytest.mark.parametrize(
    "damage",
    [
        "unmarked",
        "foreign",
        "count",
        "prompt",
        "hint",
        "edited_body",
        "compaction",
        "no_history",
        "endpoint",
        "log",
    ],
)
def test_invalid_receipt_stops_without_grading_or_spending_another_slot(trial, monkeypatch, damage):
    data = tagged()
    data["total_tokens"] = 73
    if damage == "unmarked":
        del data[MODE]
    elif damage == "foreign":
        data[MODE] = "other"
    elif damage == "count":
        data[COUNT] = 1
    elif damage == "prompt":
        data["prompt_version"] = "v3"
    elif damage == "hint":
        reply = data["messages"][1]
        reply["content"] = reply["content"].replace(cart_feedback._HINTS["ping"], "unverified")
    elif damage == "edited_body":
        data["tool_calls"][0]["result"]["data"] += " "
    elif damage == "compaction":
        data["num_compactions"] = 1
    elif damage == "no_history":
        del data["messages"]
        data.update(tool_calls=[], num_llm_calls=1)
    else:
        data[damage + "_feedback_mode"] = "other"

    def child(cmd, **kwargs):
        trial.pilots.append(cmd)
        _write(Path(cmd[cmd.index("--out") + 1]), data)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", child)
    monkeypatch.setattr(batch, "grade", lambda *_: pytest.fail("unverified receipt was graded"))
    assert trial.invoke(FLAG, "--repeats", "2") == 1
    row = _read(trial.out / "runs.jsonl")
    assert row["error"] in {
        "invalid_cart_feedback",
        "unexpected_cart_feedback_mode",
        "unexpected_log_feedback_mode",
        "unexpected_endpoint_feedback_mode",
        "unexpected_prompt_version",
    }
    assert row[MODE] == REV and COUNT not in row and row["grade"] is None
    assert row["total_tokens"] == 73 and len(trial.pilots) == 1
    assert not (trial.out / "S01-r1.json").exists()


@pytest.mark.parametrize("strip", [False, True])
def test_ordinary_run_and_legacy_adoption_reject_cart_headers_even_without_mode(trial, monkeypatch, strip):
    data = tagged()
    if strip:
        del data[MODE]

    def child(cmd, **kwargs):
        _write(Path(cmd[cmd.index("--out") + 1]), data)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", child)
    trial.out.mkdir(parents=True)
    answer = trial.out / "S01-r1.json"
    row = batch.run_one("S01", answer, 5, [])
    assert row["error"] == "unexpected_cart_feedback_mode" and COUNT not in row
    legacy = {"scenario": "S01", "repeat": 1, "answer_file": str(answer.relative_to(batch.REPO)), "exit": 0}
    with pytest.raises(SystemExit, match="(?i)cart"):
        batch._check_adoption(batch.Journal(trial.out), legacy, {"id": "S01"})


@pytest.mark.parametrize(
    "first,second",
    [([], [FLAG]), ([FLAG], []), ([FLAG], ["--endpoint-feedback"]), ([FLAG], ["--log-feedback"])],
)
def test_mode_switch_cannot_reuse_a_sealed_answer_or_raise_the_start_limit(trial, first, second):
    assert trial.invoke(*first, "--max-starts", "1") == 0
    protected = [trial.out / name for name in (".batch/plan.json", "runs.jsonl", "S01-r1.json")]
    before = [p.read_bytes() for p in protected]
    with pytest.raises(SystemExit):
        trial.invoke(*second, "--repeats", "2", "--max-starts", "3")
    assert [p.read_bytes() for p in protected] == before and len(trial.pilots) == 1


def test_feedback_revision_change_requires_a_new_plan(trial, monkeypatch):
    assert trial.invoke(FLAG) == 0
    monkeypatch.setattr(cart_feedback, "MODE", "future")
    with pytest.raises(SystemExit):
        trial.invoke(FLAG, "--repeats", "2")
    assert len(trial.pilots) == 1


@pytest.mark.parametrize("key,value", [(MODE, None), (COUNT, False), (COUNT, -1), (COUNT, 1)])
def test_pending_index_rejected_before_limit_increase(trial, key, value):
    assert trial.invoke(FLAG) == 0
    plan = trial.out / ".batch/plan.json"
    before = plan.read_bytes()
    row = _read(trial.out / "runs.jsonl")
    row[key] = value
    _write(trial.out / ".batch/ready-1.json", {"row": row})
    with pytest.raises(SystemExit, match="(?i)cart"):
        trial.invoke(FLAG, "--repeats", "2", "--max-starts", "10")
    assert plan.read_bytes() == before and len(trial.pilots) == 1


@pytest.mark.parametrize("tamper", [False, True])
def test_pending_recovery_checks_the_receipt_as_well_as_index_metadata(trial, monkeypatch, tamper):
    stage = batch.Journal.stage

    def interrupt(journal, shard, row, answer):
        if tamper:
            row.update(tool_calls=1, cart_hint_count=1)
        stage(journal, shard, row, answer)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(batch.Journal, "stage", interrupt)
        with pytest.raises(KeyboardInterrupt):
            trial.invoke(FLAG, "--max-starts", "1")
    plan = trial.out / ".batch/plan.json"
    before = plan.read_bytes()
    if tamper:
        with pytest.raises(SystemExit, match="(?i)cart"):
            trial.invoke(FLAG, "--max-starts", "2")
        assert plan.read_bytes() == before and not (trial.out / "S01-r1.json").exists()
    else:
        assert trial.invoke(FLAG) == 0
        assert _read(trial.out / "runs.jsonl")[COUNT] == 0
    assert len(trial.pilots) == 1


@pytest.mark.parametrize("enabled", [True, False])
def test_run_one_never_reuses_or_overwrites_an_existing_receipt(trial, tmp_path, enabled):
    answer = tmp_path / "preserved.json"
    _write(answer, tagged())
    before = answer.read_bytes()
    row = batch.run_one("S01", answer, 5, [], cart_feedback=enabled)
    assert row["error"] == "existing_output" and COUNT not in row
    assert answer.read_bytes() == before and not trial.pilots and not trial.asks


def test_changed_sealed_answer_cannot_be_silently_reused_on_resume(trial):
    assert trial.invoke(FLAG, "--max-starts", "1") == 0
    plan = trial.out / ".batch/plan.json"
    before = plan.read_bytes()
    answer = trial.out / "S01-r1.json"
    data = _read(answer)
    data["result"] = "changed"
    _write(answer, data)
    with pytest.raises(SystemExit):
        trial.invoke(FLAG, "--max-starts", "3", "--repeats", "2")
    assert len(trial.pilots) == 1 and plan.read_bytes() == before
    assert not (trial.out / "S01-r2.json").exists()


def test_untagged_existing_index_is_not_reclassified_as_cart_feedback(trial):
    trial.out.mkdir(parents=True)
    _write(trial.out / "runs.jsonl", {"scenario": "S01", "repeat": 1})
    with pytest.raises(SystemExit, match="new tag"):
        trial.invoke(FLAG)
    assert not (trial.out / ".batch/plan.json").exists() and not trial.pilots


def test_failed_attempt_preserves_mode_and_usage_without_claiming_zero_hints(trial, monkeypatch):
    def failed(*args):
        return {"error": "holmes_timeout", "exit": None, "total_tokens": 23, "usage_incomplete": True}

    monkeypatch.setattr(pilot.holmes_io, "run_cli", failed)
    assert trial.invoke(FLAG) == 1
    row = _read(trial.out / "runs.jsonl")
    attempt = _read(batch.REPO / row["answer_file"])
    assert attempt[MODE] == row[MODE] == REV
    assert row["total_tokens"] == 23 and row["usage_incomplete"] and row["grade"] is None
    assert COUNT not in row and COUNT not in attempt and trial.lifecycle[-1] == "reset"
    assert not (trial.out / "S01-r1.json").exists()
