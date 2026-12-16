"""Use only synthetic histories and a temporary output directory."""

import json
from types import SimpleNamespace

import pytest
from test_coach_experiment import tagged
from test_coach_feedback_repro import Result, _example
from test_coach_followup import _private, tag_history
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, query
from test_tool_localization_query import _raw

from scripts import coach_followup as cli
from scripts import log_arguments_repro, trajectory_cost
from triage import coach_experiment, coach_feedback


def _write(folder, raw, index=0):
    path = folder / trajectory_cost.FILES[index]
    path.write_text(json.dumps(raw), encoding="utf8")
    return path


def _zero():
    return {
        "prompt_version": "v4",
        "result": "finished",
        "messages": [{"role": "assistant", "content": "finished"}],
        "tool_calls": [],
        coach_experiment.MODE: coach_feedback.MODE,
    }


def test_hint_level_next_step_is_not_a_count_of_decisions(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(log_arguments_repro, "load", lambda *_: pytest.fail("no serializer for real inputs"))
    path = _write(tmp_path, tagged())
    original = path.read_bytes()
    out = tmp_path / "summary.json"
    args = ["--archive", str(path), "--out", str(out)]
    assert cli.main(args) == 0
    stored = out.read_bytes()
    _private(stored.decode())
    data = json.loads(stored)
    totals = data["summary"]
    assert json.loads(capsys.readouterr().out) == {"source": "archive", **totals}
    assert totals["runs"] == totals["with_hints"] == totals["decisions_with_hints"] == 1
    assert totals["hints"] == totals["previews"] == 3
    assert totals["next_by_hint"] == {"same_tool": 1, "other_tools": 2}
    assert totals["with_immediate_match"] == totals["with_later_match"] == totals["evidence_calls"] == 1
    assert totals["evidence_links"] == {"endpoint_fields": 1}
    with pytest.raises(SystemExit):
        cli.main(args)
    assert out.read_bytes() == stored and path.read_bytes() == original


def test_reused_reply_is_unique_only_within_one_run_and_zero_hint_runs_remain(tmp_path):
    shared = tag_history(_raw([query(IP, err=BAD_IP), query(IP, err=BAD_IP)], [query(ADDRESS, OK)]))
    for i, _ in enumerate(trajectory_cost.FILES):
        _write(tmp_path, shared if i < 2 else _zero(), i)
    report = cli.report(archive=tmp_path)
    totals = report["summary"]
    assert totals["runs"] == 24 and totals["with_hints"] == 2
    assert totals["hints"] == totals["with_later_match"] == totals["later_links"] == 4
    assert totals["matching_calls"] == totals["shared_calls"] == 2
    assert totals["later_calls"] == totals["evidence_calls"] == 2
    assert totals["evidence_links"] == {"endpoint_fields": 4}
    assert totals["repeat_calls"] == totals["with_repeat"] == 0
    assert [c["shared_calls"] for c in report["checks"][:2]] == [[3], [3]]


def test_only_later_repeat_and_only_later_repair_match(tmp_path):
    raw = _raw([query(IP, err=BAD_IP)], [query(IP, err=BAD_IP)], [query(ADDRESS, OK)])
    totals = cli.report(archive=_write(tmp_path, tag_history(raw)))["summary"]
    assert totals["with_repeat"] == totals["repeat_calls"] == totals["with_repeated_error"] == 1
    assert totals["with_later_match"] == 2 and totals["with_immediate_match"] == 1
    assert totals["later_links"] == 3 and totals["later_calls"] == 2


def test_simulation_is_labeled_and_never_claims_the_model_saw_a_hint(tmp_path, monkeypatch):
    path = _write(tmp_path, _example())
    saved = path.read_bytes()
    monkeypatch.setattr(trajectory_cost, "FILES", (path.name,))
    monkeypatch.setattr(trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(log_arguments_repro, "load", lambda _: SimpleNamespace(result_type=Result))
    simulated = cli.report(simulate=tmp_path)
    assert simulated["source"] == "simulated_headers_unchanged_actions"
    assert simulated["summary"]["hints"] == 2 and path.read_bytes() == saved
    with pytest.raises(ValueError):
        cli.report(archive=path)


@pytest.mark.parametrize("case", ["unmarked", "bad_file", "incomplete", "dual"])
def test_rejects_the_entire_report_without_exposing_a_message(tmp_path, capsys, case):
    path = _write(tmp_path, tagged())
    source = path
    if case == "unmarked":
        _write(tmp_path, _example())
    elif case == "bad_file":
        path.write_bytes(b'{"result":"secret","result":"second"}')
    elif case == "incomplete":
        source = tmp_path
    out = tmp_path / "report.json"
    extra = ["--simulate", str(tmp_path)] if case == "dual" else []
    with pytest.raises(SystemExit):
        cli.main(["--archive", str(source), "--out", str(out), *extra])
    capture = capsys.readouterr()
    assert not out.exists() and not capture.out and "secret" not in capture.err
    _private(capture.err)
