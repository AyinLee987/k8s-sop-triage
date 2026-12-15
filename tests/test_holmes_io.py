"""No live scenario, subprocess, credentials or cluster required."""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot
from triage import holmes_io


@pytest.fixture
def stub_pilot(tmp_path, monkeypatch):
    events = []
    world = SimpleNamespace(ns="test", confirm_since="test")
    for stage in ("verify_healthy", "inject", "confirm", "reset"):
        setattr(world, stage, lambda *a, stage=stage: events.append(stage))
    scenario = {"id": "S01", "symptom": "slow", "answer": {"object": {}, "cause_category": "test"}}
    monkeypatch.setattr(pilot, "OUT", tmp_path)
    monkeypatch.setattr(pilot, "load_dotenv", lambda: None)
    monkeypatch.setattr(pilot, "load_scenarios", lambda **_: [scenario])
    monkeypatch.setattr(pilot, "make_lifecycle", lambda *_: world)
    monkeypatch.setattr(pilot, "KubectlRunner", lambda **_: None)
    monkeypatch.setattr(pilot, "cfg", lambda *_: "unused")
    monkeypatch.setattr(pilot, "path_cfg", lambda *_: "unused")
    monkeypatch.setattr(batch, "REPO", tmp_path)
    return events


def simulate(monkeypatch, content, code, calls):
    def run(cmd, **kwargs):
        calls.append(1)
        if code == 124:
            raise subprocess.TimeoutExpired(cmd, 1)
        param = "--json-output-file" if "--json-output-file" in cmd else "--out"
        if content is not None:
            Path(cmd[cmd.index(param) + 1]).write_text(content, encoding="utf-8")
        return subprocess.CompletedProcess(cmd, code, b"", b"not for publication")

    monkeypatch.setattr(subprocess, "run", run)


@pytest.mark.parametrize(
    ("content", "status"),
    [
        ('{"result":"ok","total_tokens":22}', 0),
        ('{"result":"old","total_tokens":22}', 7),
        ("", 0),
        (None, 0),
        (None, 124),
        ('{"result":" "}', 0),
        ('{"result":"a","result":"b"}', 0),
        ('{"result":"ok","error":true}', 0),
        ('{"result":"ok","tool_calls":[null]}', 0),
        ('{"result":"ok","prompt_tokens":true}', 0),
        ('{"result":"ok","prompt_tokens":9223372036854775808}', 0),
    ],
)
def test_failed_pilot_always_resets_and_cannot_claim_success(
    stub_pilot, monkeypatch, tmp_path, content, status, capsys
):
    out = tmp_path / "example.json"
    calls = []
    simulate(monkeypatch, content, status, calls)
    monkeypatch.setattr(sys, "argv", ["pilot", "S01", "--out", str(out)])
    ok = status == 0 and content.startswith('{"result":"ok","total_tokens"') if content else False
    assert (pilot.main() == 0) == ok
    assert stub_pilot == ["verify_healthy", "inject", "confirm", "reset"]
    assert calls == [1]
    assert "not for publication" not in str(capsys.readouterr())
    if ok:
        assert json.loads(out.read_bytes())["frame"] == "prod"
    if status == 7:
        record = json.loads(out.read_bytes())
        assert record["error"] == "holmes_exit" and record["total_tokens"] == 22


@pytest.mark.parametrize(
    ("content", "status", "expected"),
    [
        (None, 1, "pilot_exit"),
        (None, 0, "invalid_output"),
        (None, 124, "pilot_timeout"),
        ("{", 0, "invalid_output"),
        ('{"result":"\\t"}', 0, "missing_answer"),
        ('{"result":"partial","total_tokens":26}', 1, "pilot_exit"),
        ('{"result":"old","messages":[{"role":"assistant","content":"new"}]}', 0, "answer_mismatch"),
        ('{"result":"ok","metadata":{"finish_reason":"length"}}', 0, "incomplete_answer"),
        ('{"result":"ok","total_tokens":25,"tool_calls":[]}', 0, None),
    ],
)
def test_batch_never_grades_failed_process(stub_pilot, monkeypatch, tmp_path, content, status, expected):
    calls = []
    simulate(monkeypatch, content, status, calls)
    row = batch.run_one("S01", tmp_path / "test.json", 2, [])
    assert row.get("error") == expected
    assert ("answer" in row) == (expected is None)
    if status == 1 and content:
        assert row["total_tokens"] == 26
    assert "not for publication" not in str(row)
    assert calls == [1]


def test_stale_file_blocks_call_before_cluster_steps(stub_pilot, monkeypatch, tmp_path):
    out = tmp_path / "old.json"
    out.write_bytes(b'{"result":"ok"}')
    calls = []
    simulate(monkeypatch, None, 0, calls)
    monkeypatch.setattr(sys, "argv", ["pilot", "S01", "--out", str(out)])
    with pytest.raises(SystemExit, match="already exists"):
        pilot.main()
    assert batch.run_one("S01", out, 2, [])["error"] == "existing_output"
    assert not calls and not stub_pilot
    assert out.read_bytes() == b'{"result":"ok"}'


def test_failed_replace_leaves_prior_summary_intact(tmp_path, monkeypatch):
    out = tmp_path / "runs.jsonl"
    out.write_bytes(b"prior")

    def fail(*_):
        raise OSError("disk")

    monkeypatch.setattr(holmes_io.os, "replace", fail)
    with pytest.raises(OSError):
        holmes_io.write_atomic(out, "next")
    assert out.read_bytes() == b"prior"
    assert list(tmp_path.iterdir()) == [out]


def test_log_ms_preflight_and_child_command(stub_pilot, monkeypatch, tmp_path):
    monkeypatch.setattr(pilot, "HOLMES", "holmes")
    out = tmp_path / "experiment.json"
    monkeypatch.setattr(sys, "argv", ["pilot", "S01", "--out", str(out), "--log-window-ms"])
    monkeypatch.delenv("USE_LEGACY_KUBERNETES_LOGS", raising=False)

    def fail():
        raise ValueError("wrong package")

    monkeypatch.setattr(pilot.log_precision, "installed_root", fail)
    with pytest.raises(SystemExit, match="pinned"):
        pilot.main()
    assert not stub_pilot
    monkeypatch.setattr(pilot.log_precision, "installed_root", lambda: tmp_path)

    def stub(cmd, **kw):
        assert cmd[:2] == [sys.executable, "-I"]
        assert Path(cmd[2]).name == "holmes_log_ms.py" and cmd[3] == "ask"
        raw = Path(cmd[cmd.index("--json-output-file") + 1])
        assert raw != out
        raw.write_text('{"result":"ok"}', encoding="utf8")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", stub)
    assert pilot.main() == 0
    assert json.loads(out.read_bytes())["log_window_mode"] == "fixed-ms-v1"
    assert stub_pilot == ["verify_healthy", "inject", "confirm", "reset"]


@pytest.mark.parametrize("selected,stored", [(True, None), (False, "fixed-ms-v1"), (True, "fixed-ms-v1")])
def test_batch_rejects_wrong_log_arm(stub_pilot, monkeypatch, tmp_path, selected, stored):
    out = tmp_path / "trial.json"

    def stub(cmd, **kw):
        assert ("--log-window-ms" in cmd) == selected
        assert cmd[cmd.index("--model") + 1] == "simulated"
        out.write_text(json.dumps({"result": "ok", "log_window_mode": stored}), encoding="utf8")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(subprocess, "run", stub)
    row = batch.run_one("S01", out, 2, [], model="simulated", log_window_ms=selected)
    if selected and stored:
        assert row["log_window_mode"] == stored
    else:
        assert row["error"] == "unexpected_log_window_mode"


def block(text, lang="json"):
    fence = chr(96) * 3
    return f"{fence}{lang}\n{text}\n{fence}"


DRAFT = block('{"root_causes":[{"object":"cartservice","cause":"draft"}]}') + "\n"


@pytest.mark.parametrize(
    ("text", "status"),
    [
        (DRAFT + "请忽略以上诊断", "nonfinal"),
        (DRAFT + block('{"root_causes":['), "malformed"),
        (DRAFT + block('{"root_causes":[]}')[:-2], "malformed"),
        (DRAFT + block('{"root_causes":[],"root_causes":[]}'), "malformed"),
        (DRAFT + block('{"root_causes":[],"part":{"k":1,"k":2}}'), "malformed"),
        (DRAFT + block('{"root_causes":[],"score":1e999}'), "malformed"),
        (DRAFT + block('{"root_causes":[],"score":NaN}'), "malformed"),
        (DRAFT + block(r'{"root_causes":[],"note":"\ud83d"}'), "malformed"),
        (DRAFT + block('{"root_causes":[],"error":"incomplete"}'), "reported_error"),
        (DRAFT + block('{"root_causes":[],"error":[]}'), "reported_error"),
        ('{"root_causes":[],"error":0}', "reported_error"),
        (DRAFT + block('{"root_causes":[],"finish_reason":"length"}'), "incomplete_answer"),
        ('{"root_causes":[],"finish_reason":false}', "incomplete_answer"),
        ('{"maybe":{"root_causes":[]}', "malformed"),
        ('示例 {"root_causes":[]} 不适用', "unstructured"),
    ],
)
def test_one_final_report_is_required(stub_pilot, monkeypatch, tmp_path, text, status):
    from scripts import anchoring_pilot
    from triage.trajectory import parse_report

    assert holmes_io.diagnosis_block(text) == (None, status)
    assert anchoring_pilot.last_json(text) is None
    assert parse_report({"result": text, "answer": {"root_causes": []}}) is None
    calls = []
    simulate(monkeypatch, json.dumps({"result": text, "total_tokens": 22}), 0, calls)
    row = batch.run_one("S01", tmp_path / "test.json", 2, [])
    assert len(calls) == 1 and row["total_tokens"] == 22 and row["answer"] == text
    assert not row.get("error") and row["root_causes"] is None and row["report_status"] == status


def test_final_claims_must_have_objects_and_reasons(stub_pilot, monkeypatch, tmp_path):
    for i, claims in enumerate(([None], [{"object": "shop"}], [{"object": "", "cause": "timeout"}])):
        text = block(json.dumps({"root_causes": claims}))
        simulate(monkeypatch, json.dumps({"result": text}), 0, [])
        row = batch.run_one("S01", tmp_path / f"{i}.json", 2, [])
        assert row["report_status"] == "invalid_claims" and row["root_causes"] is None


@pytest.mark.parametrize("lang", ["json", "JSON", "JsOn"])
def test_final_diagnosis_is_separate_from_action_authorization(stub_pilot, monkeypatch, tmp_path, lang):
    from scripts import anchoring_pilot, holmes_loop
    from triage.trajectory import parse_report

    fresh = {"root_causes": [{"object": "shop", "cause": "observed"}]}
    text = DRAFT + block(json.dumps(fresh), lang) + "\n"
    assert anchoring_pilot._diagnosis(text, "base") == parse_report({"result": text}) == fresh
    assert holmes_loop._actionable_plan(text)[0] is None
    simulate(monkeypatch, json.dumps({"result": text}), 0, [])
    row = batch.run_one("S01", tmp_path / "test.json", 2, [])
    assert row["report_status"] == "complete" and row["root_causes"] == fresh["root_causes"]


@pytest.mark.parametrize(
    ("payload", "exit_code", "reason"),
    [
        ('"error":0', 0, "holmes_error"),
        ('"error":[]', 0, "holmes_error"),
        ('"extra":1e999', 0, "invalid_output"),
        (r'"note":"\ud800"', 0, "invalid_output"),
        ('"error":{}', 7, "holmes_exit"),
        ('"finish_reason":"length"', 0, "incomplete_answer"),
        ('"error":null', 124, "holmes_timeout"),
    ],
)
def test_pilot_only_publishes_valid_counters_on_failure(
    stub_pilot, monkeypatch, tmp_path, payload, exit_code, reason
):
    out = tmp_path / "answer.json"
    calls = []

    def run(cmd, **kwargs):
        staged = Path(cmd[cmd.index("--json-output-file") + 1])
        calls.append(staged)
        staged.write_text('{"result":"PRIVATE","total_tokens":17,' + payload + "}", encoding="utf8")
        assert staged != out and not out.exists()
        if exit_code == 124:
            raise subprocess.TimeoutExpired(cmd, 1)
        return subprocess.CompletedProcess(cmd, exit_code)

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(sys, "argv", ["pilot", "S01", "--out", str(out)])
    assert pilot.main() == (124 if exit_code == 124 else 1)
    assert stub_pilot[-1] == "reset" and len(calls) == 1 and not calls[0].exists()
    data = json.loads(out.read_bytes())
    assert data["error"] == reason and data["total_tokens"] == 17 and data["usage_incomplete"]
    assert "result" not in data and "prompt" not in data and "PRIVATE" not in str(data)


def test_batch_timeout_after_response_retains_cost_without_accepting_answer(stub_pilot, monkeypatch, tmp_path):
    out = tmp_path / "answer.json"

    def timeout(cmd, **_):
        out.write_text('{"result":"PRIVATE","total_tokens":37,"num_llm_calls":false}', encoding="utf8")
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(subprocess, "run", timeout)
    row = batch.run_one("S01", out, 2, [])
    assert row["error"] == "pilot_timeout" and row["usage_incomplete"]
    assert row["total_tokens"] == 37 and row["num_llm_calls"] is None
    assert "answer" not in row and "PRIVATE" not in str(row)
