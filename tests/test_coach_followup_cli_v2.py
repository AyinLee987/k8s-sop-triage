"""Local coach reports over synthetic histories, including a serializer with no parameter echo."""

import json
from types import SimpleNamespace

import pytest
from test_coach_experiment import KEY, MODE, tagged
from test_coach_experiment_v2 import V2, tagged_v2
from test_coach_feedback_repro import Result
from test_coach_followup import _private
from test_coach_followup_cli import _write, _zero
from test_coach_service_targets import _calls
from test_endpoint_query import BAD_IP, IP, query
from test_query_arguments import _FILTER, _LABEL
from test_query_arguments_history import _control, _history

from scripts import coach_followup as cli
from scripts import log_arguments_repro, trajectory_cost
from triage import tool_evidence


class FakeResult(Result):
    def to_llm_message(self, extra_metadata=None, supports_vision=True):
        msg = super().to_llm_message(extra_metadata, supports_vision)
        if self.saved["result"]["params"] == {}:
            msg["content"] = msg["content"].split(tool_evidence._END, 1)[1]
        return msg


def _run(tmp_path, capsys, option, source):
    out = tmp_path / "report.json"
    args = [
        option,
        str(source),
        "--query-arguments",
        "--service-targets",
        "--out",
        str(out),
    ]
    assert cli.main(args) == 0
    captured = capsys.readouterr()
    text = out.read_text(encoding="utf8")
    data, console = json.loads(text), json.loads(captured.out)
    assert data["mode"] == console["mode"] == V2 and console["source"] == data["source"]
    assert console["service_targets"] == data["service_targets"]["summary"]
    assert console["by_code"] == data["summary"]["by_code"] and "checks" not in console
    for output in (text, captured.out, captured.err):
        _private(output)
        for private in (
            _LABEL,
            _FILTER,
            ".spec.private",
            "192.0.2.",
            "targetPort",
            str(tmp_path),
        ):
            assert private not in output
    return data


def test_only_the_linked_endpoint_reply_supports_a_service_target(tmp_path, capsys):
    service, page = _calls()
    raw = tagged_v2(
        ["table", "jq", query(IP, err=BAD_IP)],
        [_control("table"), _control("jq", expr=".spec.private", rows=1), service],
        [page],
    )
    path = _write(tmp_path, raw)
    data = _run(tmp_path, capsys, "--archive", path)
    assert data == cli.report(archive=path, mode=V2, with_targets=True)
    assert data["source"] == "archive" and json.loads(path.read_bytes()) == raw
    summary = data["summary"]
    assert summary["by_code"] == {"query_unquoted": 2, "jq_index": 1}
    assert summary["decisions_with_hints"] == 1
    assert summary["evidence_links"] == {
        "query_exact": 1,
        "query_changed_projection": 1,
        "endpoint_fields": 1,
    }
    links = {row["call"]: row["later"] for row in data["checks"][0]["rows"]}
    assert [
        (r["call"], r["evidence"], r.get("query_result"))
        for i in (1, 2, 3)
        for r in links[i]
    ] == [
        (4, "query_exact", "empty"),
        (5, "query_changed_projection", "nonempty"),
        (7, "endpoint_fields", None),
    ]
    targets = data["service_targets"]
    assert targets["summary"]["links"] == targets["summary"]["pages_with_target"] == 1
    (target,) = targets["runs"][path.stem]["rows"]
    assert target["call"] == 7 and target["sources"] == [
        {"call": 3, "evidence": "endpoint_fields"}
    ]


def test_simulated_repeated_query_links_one_reply_without_certifying_a_target(
    tmp_path, monkeypatch, capsys
):
    raw = _history(["table"], ["table"], [_control("table", rows=1)])
    path = _write(tmp_path, raw)
    monkeypatch.setattr(trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(trajectory_cost, "FILES", (path.name,))
    monkeypatch.setattr(
        log_arguments_repro, "load", lambda _: SimpleNamespace(result_type=FakeResult)
    )
    baseline = cli.report(simulate=tmp_path)
    assert baseline["mode"] == MODE and baseline["summary"]["hints"] == 0
    data = _run(tmp_path, capsys, "--simulate", tmp_path)
    assert data["source"] == "simulated_headers_unchanged_actions"
    assert data["summary"]["by_code"] == {"query_unquoted": 2}
    assert data["summary"]["with_repeated_error"] == 1
    assert data["summary"]["evidence_links"] == {"query_exact": 2}
    assert data["summary"]["evidence_calls"] == 1
    (check,) = data["checks"]
    assert check["shared_calls"] == [3]
    assert [link["evidence"] for row in check["rows"] for link in row["later"]] == [
        "none",
        "query_exact",
        "query_exact",
    ]
    targets = data["service_targets"]["summary"]
    assert targets["links"] == targets["pages_with_target"] == 0
    assert json.loads(path.read_bytes()) == raw


@pytest.mark.parametrize("mode,other", [(MODE, V2), (V2, MODE)])
@pytest.mark.parametrize("record", [_zero, tagged], ids=["zero", "shared-hints"])
def test_identical_transcripts_cannot_cross_groups_at_the_end_of_a_cohort(
    tmp_path, monkeypatch, capsys, mode, other, record
):
    monkeypatch.setattr(trajectory_cost, "FILES", trajectory_cost.FILES[:2])
    raw = record()
    _write(tmp_path, raw | {KEY: mode})
    _write(tmp_path, raw | {KEY: mode}, 1)
    assert cli.report(archive=tmp_path, mode=mode)["summary"]["runs"] == 2
    _write(tmp_path, raw | {KEY: other}, 1)
    with pytest.raises(ValueError):
        cli.report(archive=tmp_path, mode=mode)
    flags = ["--query-arguments"] if mode == V2 else []
    out = tmp_path / "invalid.json"
    with pytest.raises(SystemExit) as exc:
        cli.main(["--archive", str(tmp_path), "--out", str(out), *flags])
    captured = capsys.readouterr()
    assert exc.value.code == 2 and not out.exists() and not captured.out
    assert str(tmp_path) not in captured.err
