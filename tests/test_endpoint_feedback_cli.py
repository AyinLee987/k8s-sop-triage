"""Exercise both learning CLIs in memory. No installed Holmes, paid requests or live tools."""

import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from types import ModuleType

import pytest
import test_log_assertion_cli as learning
from test_endpoint_feedback import CASES, archived
from test_endpoint_query import IP, query

from scripts import holmes_batch as batch
from scripts import holmes_log_feedback as launcher
from scripts import holmes_pilot as pilot
from triage import endpoint_experiment, endpoint_feedback, log_feedback

stub_pilot, experiment, trial = learning.stub_pilot, learning.experiment, learning.trial
FLAG = "--endpoint-feedback"
INNER = "--with-endpoint-feedback"
MODE = endpoint_experiment.MODE
COUNT = endpoint_experiment.COUNT
REV = endpoint_feedback.MODE


def load(path):
    return json.loads(path.read_bytes())


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf8")


@pytest.mark.parametrize("options", [[], ["--log-window-ms"], ["--prompt", "v4"], ["--log-assertions"]])
def test_disabled_by_default_and_only_one_adapter_installed_per_trial(trial, options):
    assert trial.invoke(FLAG, *options) == trial.invoke(FLAG, *options) == 0
    assert trial.lifecycle == ["verify_healthy", "inject", "confirm", "reset"]
    (pilot_command,) = trial.pilots
    (ask,) = trial.asks
    assert pilot_command.count(FLAG) == 1 and FLAG not in ask
    expected = [sys.executable, "-I", str(pilot.REPO / "scripts" / "holmes_log_feedback.py")]
    if "--log-window-ms" in options:
        expected.append("--with-window-ms")
    assert ask[: ask.index("ask")] == [*expected, INNER]
    assert INNER not in ask[ask.index("ask") :]
    if "--log-assertions" not in options:
        assert ask[ask.index("ask") + 1] == trial.original
    raw = load(trial.out / "S01-r1.json")
    row = load(trial.out / "runs.jsonl")
    plan = load(trial.out / ".batch/plan.json")["plan"]
    assert all(r[MODE] == REV and "log_feedback_mode" not in r for r in (plan, raw, row))
    assert COUNT not in raw and COUNT not in plan and row[COUNT] == 0
    assert "0 recorded at least one verified hint" in (trial.out / "summary.md").read_text(encoding="utf8")
    with pytest.raises(SystemExit, match="parameters changed"):
        trial.invoke(*options, "--repeats", "2")
    assert len(trial.pilots) == 1


def test_ordinary_runs_do_not_gain_mode_or_new_limits(trial):
    assert trial.invoke() == 0
    for record in (
        load(trial.out / "S01-r1.json"),
        load(trial.out / "runs.jsonl"),
        load(trial.out / ".batch/plan.json")["plan"],
    ):
        assert MODE not in record and COUNT not in record
    assert "EndpointSlice feedback" not in (trial.out / "summary.md").read_text(encoding="utf8")
    assert trial.asks[0][0] == "holmes"
    with pytest.raises(SystemExit, match="parameters changed"):
        trial.invoke(FLAG, "--repeats", "2", "--max-starts", "3")
    assert len(trial.pilots) == 1


@pytest.mark.parametrize(
    "change,requested",
    [
        ({"app": "other"}, "auto"),
        ({"bank": 3}, "v4"),
        ({"bank": 5}, "auto"),
        ({"pool": "test"}, "v4"),
        ({"pool": "val"}, "v4"),
        ({"split": "holdout"}, "auto"),
        ({}, "v3"),
        ({}, "v2"),
    ],
)
def test_neither_cli_can_override_the_learning_boundary(trial, monkeypatch, change, requested):
    trial.scenarios.append({**trial.scenarios[0], "id": "S02", **change})
    with pytest.raises(SystemExit, match=FLAG):
        trial.invoke(FLAG, "--scenarios", "S01,S02", "--prompt", requested, "--finalize")
    monkeypatch.setattr(sys, "argv", ["pilot", "S02", FLAG, "--prompt", requested, "--allow-test"])
    with pytest.raises(SystemExit, match=FLAG):
        pilot.main()
    assert not trial.out.exists() and not trial.asks and not trial.pilots and not trial.lifecycle


@pytest.mark.parametrize("other", ["--accept-legacy", "--log-feedback"])
def test_reject_incompatible_runs_before_creating_a_plan(trial, other, monkeypatch):
    with pytest.raises(SystemExit) as exc:
        trial.invoke(FLAG, other)
    assert exc.value.code == 2
    if other == "--log-feedback":
        monkeypatch.setattr(sys, "argv", ["pilot", "S01", FLAG, other])
        with pytest.raises(SystemExit) as exc:
            pilot.main()
        assert exc.value.code == 2
    assert not trial.pilots and not trial.out.exists()


@pytest.mark.parametrize("window", [False, True])
def test_launcher_uses_same_version_check_and_strips_internal_option(tmp_path, monkeypatch, window):
    events = []
    monkeypatch.setattr(log_feedback, "installed_root", lambda: tmp_path)
    cli = ModuleType("holmes.main")
    cli.run = lambda: events.append(list(sys.argv))
    monkeypatch.setitem(sys.modules, "holmes", ModuleType("holmes"))
    monkeypatch.setitem(sys.modules, "holmes.main", cli)
    monkeypatch.setattr(launcher, "_configure", lambda root, ms, *, adapter: events.append((root, ms, adapter)))
    monkeypatch.setattr(
        sys, "argv", ["launcher", *(["--with-window-ms"] if window else []), INNER, "ask", "hello"]
    )
    launcher.main()
    assert events == [(tmp_path, window, endpoint_feedback), ["holmes", "ask", "hello"]]


def _receipt(*items):
    data = archived(*items)
    data["prompt_version"] = "v4"
    return data


def test_replay_counts_only_verified_hints_even_with_two_equal_histories():
    data = _receipt(CASES[0][0], CASES[2][0], query(IP))
    data["conversation_history"] = deepcopy(data["messages"])
    saved = deepcopy(data)
    assert endpoint_experiment.check(data, REV) == (None, 2)
    assert data == saved
    data.pop("messages")
    assert endpoint_experiment.check(data, REV) == (None, 2)
    assert endpoint_experiment.check(_receipt(query(IP)), REV) == (None, 0)


def test_end_to_end_with_and_without_an_applicable_query(trial, monkeypatch):
    def simulate(command, env, path):
        trial.asks.append(command)
        data = _receipt(CASES[0][0], CASES[2][0]) if len(trial.asks) == 1 else _receipt(query(IP))
        data.pop(MODE)
        data["messages"][1]["content"] = command[command.index("ask") + 1]
        return data

    monkeypatch.setattr(pilot.holmes_io, "run_cli", simulate)
    assert trial.invoke(FLAG, "--repeats", "2") == 0
    assert trial.invoke(FLAG, "--repeats", "2") == 0
    rows = [json.loads(x) for x in (trial.out / "runs.jsonl").read_text(encoding="utf8").splitlines()]
    assert [r[COUNT] for r in rows] == [2, 0] and len(trial.asks) == 2
    assert all(r[MODE] == REV for r in rows)
    summary = (trial.out / "summary.md").read_text(encoding="utf8")
    assert (
        "enabled on 2" in summary
        and "1 recorded at least one verified hint" in summary
        and "2 hints overall" in summary
    )


@pytest.mark.parametrize(
    "change",
    [
        "unmarked",
        "wrong",
        "old_prompt",
        "self_report",
        "log_mode",
        "no_hint",
        "foreign_hint",
        "wrong_command",
        "compaction",
        "missing_messages",
        "extra_hint",
    ],
)
def test_bad_or_unverifiable_result_stops_without_consuming_a_second_slot_or_losing_usage(
    trial, monkeypatch, change
):
    data = _receipt(CASES[0][0])
    if change == "unmarked":
        data.pop(MODE)
    elif change == "wrong":
        data[MODE] = "foreign"
    elif change == "old_prompt":
        data["prompt_version"] = "v3"
    elif change == "self_report":
        data[COUNT] = 1
    elif change == "log_mode":
        data["log_feedback_mode"] = log_feedback.MODE
    elif change == "compaction":
        data["num_compactions"] = 1
    elif change == "missing_messages":
        del data["messages"]
    elif change == "wrong_command":
        data["messages"][2]["tool_calls"][0]["function"]["arguments"] = "{}"
    else:
        msg = data["messages"][3]
        if change == "foreign_hint":
            msg["content"] = msg["content"].replace(endpoint_feedback.ADDRESS, "other")
        elif change == "no_hint":
            msg["content"] = msg["content"].replace(
                json.dumps(endpoint_feedback.KEY) + ": " + json.dumps(endpoint_feedback.ADDRESS) + ", ", ""
            )
        else:
            msg["content"] = msg["content"].replace(
                '{"endpoint_query_hint":', '{"extra":1,"endpoint_query_hint":'
            )
    data["total_tokens"] = 73

    def child(cmd, **kw):
        trial.pilots.append(cmd)
        write(Path(cmd[cmd.index("--out") + 1]), data)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", child)
    monkeypatch.setattr(batch, "grade", lambda *_: pytest.fail("unverified result graded"))
    assert trial.invoke(FLAG, "--repeats", "2") == 1
    row = load(trial.out / "runs.jsonl")
    assert row["error"] in (
        "unexpected_endpoint_feedback_mode",
        "unexpected_log_feedback_mode",
        "unexpected_prompt_version",
        "invalid_endpoint_feedback",
    )
    assert row["total_tokens"] == 73 and row["grade"] is None and len(trial.pilots) == 1
    assert row[MODE] == REV and COUNT not in row and not (trial.out / "S01-r1.json").exists()


@pytest.mark.parametrize("strip", ["field", "both", "null", "count"])
def test_archive_and_header_each_identify_the_experiment_even_without_index(strip):
    data = _receipt(CASES[0][0])
    if strip == "field":
        data.pop(MODE)
    elif strip == "both":
        data.pop(MODE)
        data["conversation_history"] = data.pop("messages")
    elif strip == "null":
        data = {MODE: None}
    else:
        data = {COUNT: 0}
    assert endpoint_experiment.check(data, None) == ("unexpected_endpoint_feedback_mode", None)


def test_header_like_words_in_body_or_arguments_are_not_admission_markers():
    from triage import tool_evidence

    text = 'tool_call_metadata={"tool_name":"test","tool_call_id":"test"}{"endpoint_query_hint":1}'
    echo = 'Params used for the tool call: {"endpoint_query_hint":"x"}. The tool call output follows on the next line.\r\n'
    for candidate in (
        text,
        echo + text,
        "",
        None,
        [],
        "tool_call_metadata={",
        "Params used for the tool call: {}!",
    ):
        assert not tool_evidence.metadata_field(candidate, endpoint_feedback.KEY)
    assert tool_evidence.metadata_field(
        'tool_call_metadata={"endpoint_\\u0071uery_hint":1}', endpoint_feedback.KEY
    )


def test_legacy_index_cannot_hide_an_experimental_answer(trial):
    trial.out.mkdir(parents=True)
    answer = trial.out / "S01-r1.json"
    data = _receipt(CASES[0][0])
    del data[MODE]
    write(answer, data)
    row = {"scenario": "S01", "repeat": 1, "answer_file": str(answer.relative_to(batch.REPO)), "exit": 0}
    journal = batch.Journal(trial.out)
    with pytest.raises(SystemExit, match="adopt historical EndpointSlice"):
        batch._check_adoption(journal, row, {"id": "S01"})
    assert not trial.pilots


@pytest.mark.parametrize(
    "key,value",
    [
        (MODE, None),
        (MODE, "other"),
        (COUNT, -1),
        (COUNT, False),
        (COUNT, 2),
        ("prompt_version", "v3"),
        ("tool_calls", True),
        ("log_feedback_mode", "other"),
    ],
)
def test_pending_index_must_match_the_plan_before_a_limit_change(trial, key, value):
    assert trial.invoke(FLAG) == 0
    config = trial.out / ".batch/plan.json"
    row = load(trial.out / "runs.jsonl")
    row.update({key: value})
    saved = config.read_bytes()
    write(trial.out / ".batch/ready-1.json", {"row": row})
    with pytest.raises(SystemExit, match="EndpointSlice"):
        trial.invoke(FLAG, "--repeats", "2", "--max-starts", "10")
    assert config.read_bytes() == saved and len(trial.pilots) == 1


def test_staged_foreign_feedback_on_another_shard_cannot_raise_the_limit(trial):
    assert trial.invoke() == 0
    config = trial.out / ".batch/plan.json"
    saved = config.read_bytes()
    write(trial.out / ".batch/ready-2.json", {"row": {MODE: REV, COUNT: 0}})
    with pytest.raises(SystemExit, match="EndpointSlice"):
        trial.invoke("--repeats", "2", "--max-starts", "10")
    assert config.read_bytes() == saved and len(trial.pilots) == 1


def test_changed_feedback_rule_cannot_resume_existing_batch(trial, monkeypatch):
    assert trial.invoke(FLAG) == 0
    monkeypatch.setattr(endpoint_feedback, "MODE", "future")
    with pytest.raises(SystemExit, match="parameters changed"):
        trial.invoke(FLAG, "--repeats", "2")
    assert len(trial.asks) == 1


def test_no_unregistered_historical_batch_is_relabeled(trial):
    trial.out.mkdir(parents=True)
    write(trial.out / "runs.jsonl", {"scenario": "S01", "repeat": 1})
    with pytest.raises(SystemExit, match="new tag"):
        trial.invoke(FLAG)
    assert not (trial.out / ".batch/plan.json").exists() and not trial.pilots


def test_retain_failed_attempt_mode_and_charged_usage(trial, monkeypatch):
    def failed(*args):
        return {"error": "holmes_timeout", "exit": None, "total_tokens": 19, "usage_incomplete": True}

    monkeypatch.setattr(pilot.holmes_io, "run_cli", failed)
    assert trial.invoke(FLAG) == 1
    row = load(trial.out / "runs.jsonl")
    assert row["total_tokens"] == 19 and row["usage_incomplete"] and row["grade"] is None
    assert row[MODE] == load(batch.REPO / row["answer_file"])[MODE] == REV
    assert COUNT not in row and trial.lifecycle[-1] == "reset"


def test_endpoint_advice_does_not_depend_on_log_tool_selection(trial):
    pilot.os.environ["USE_LEGACY_KUBERNETES_LOGS"] = "true"
    assert trial.invoke(FLAG) == 0
    assert trial.asks[0].count(INNER) == 1


@pytest.mark.parametrize("bad", ["launcher", "version", "window"])
def test_bad_runtime_fails_before_injection(trial, monkeypatch, bad):
    flags = [FLAG]
    if bad == "launcher":
        monkeypatch.setattr(pilot, "HOLMES", "nonstandard")
    elif bad == "window":
        pilot.os.environ["USE_LEGACY_KUBERNETES_LOGS"] = "true"
        flags.append("--log-window-ms")
    else:

        def missing():
            raise ValueError("unverified version")

        monkeypatch.setattr(log_feedback, "installed_root", missing)
    monkeypatch.setattr(sys, "argv", ["pilot", "S01", *flags])
    with pytest.raises(SystemExit, match="standard CLI|pinned"):
        pilot.main()
    assert not trial.lifecycle and not trial.asks


@pytest.mark.parametrize("mutate", [False, True])
def test_pending_confirmation_uses_the_actual_answer_before_publication(trial, monkeypatch, mutate):
    stage = batch.Journal.stage

    def interrupted(self, shard, row, answer):
        if mutate:
            # Simulate a writer that hashed consistent bytes and a mismatching count.
            row["tool_calls"] = 1
            row[COUNT] = 1
        stage(self, shard, row, answer)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(batch.Journal, "stage", interrupted)
        with pytest.raises(KeyboardInterrupt):
            trial.invoke(FLAG, "--max-starts", "1")
    config = trial.out / ".batch/plan.json"
    before = config.read_bytes()
    if mutate:
        with pytest.raises(SystemExit, match="pending EndpointSlice"):
            trial.invoke(FLAG, "--max-starts", "2")
        assert before == config.read_bytes() and not (trial.out / "S01-r1.json").exists()
    else:
        assert trial.invoke(FLAG) == 0
        assert load(trial.out / "runs.jsonl")[COUNT] == 0
    assert len(trial.pilots) == 1


@pytest.mark.parametrize("enabled", [True, False])
def test_ordinary_batch_refuses_marked_answer_even_if_version_is_stripped(trial, monkeypatch, enabled):
    def fake(cmd, **kwargs):
        data = _receipt(CASES[0][0])
        if not enabled:
            del data[MODE]
        write(Path(cmd[cmd.index("--out") + 1]), data)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", fake)
    assert trial.invoke() == 1
    row = load(trial.out / "runs.jsonl")
    assert MODE not in row and COUNT not in row
    assert row["error"] == "unexpected_endpoint_feedback_mode" and row["grade"] is None


@pytest.mark.parametrize("first", [log_feedback, endpoint_feedback])
def test_an_installed_adapter_cannot_be_stacked_with_the_other(monkeypatch, first):
    class Dispatcher:
        def _invoke_llm_tool_call(self, tool_to_call):
            pytest.fail("unexpected invocation")

    from test_endpoint_feedback import Call

    marker = Call
    monkeypatch.setitem(globals(), "ToolCallResult", marker)
    first.install(Dispatcher, marker)
    for second in (endpoint_feedback, log_feedback):
        with pytest.raises(ValueError, match="dispatcher"):
            second.install(Dispatcher, marker)


@pytest.mark.parametrize("enabled", [False, True])
def test_unknown_source_binding_cannot_install_endpoint_adapter(monkeypatch, enabled):
    class Dispatcher:
        def _invoke_llm_tool_call(self, tool_to_call):
            pytest.fail("unexpected invocation")

    monkeypatch.setitem(globals(), "ToolCallResult", object() if enabled else None)
    with pytest.raises(ValueError, match="dispatcher"):
        endpoint_feedback.install(Dispatcher, object())


@pytest.mark.parametrize("survivor", ["request", "params", "scope"])
def test_missing_hint_plus_missing_provenance_cannot_be_counted_as_a_clean_zero(survivor):
    data = _receipt(CASES[0][0])
    q = data["messages"][2]["tool_calls"][0]["function"]
    m = data["messages"][3]
    result = data["tool_calls"][0]["result"]
    m["content"] = m["content"].replace(
        json.dumps(endpoint_feedback.KEY) + ": " + json.dumps(endpoint_feedback.ADDRESS) + ", ", ""
    )
    if survivor != "request":
        q["arguments"] = "{}"
    if survivor != "params":
        result["params"] = {}
    if survivor != "scope":
        result["data"] = "{}"
    assert endpoint_experiment.check(data, REV) == ("invalid_endpoint_feedback", None)
