"""Isolated v2 schedules, in-memory serializers and CLI selection. Never open a real archive."""

import json
from copy import deepcopy

import pytest
from test_coach_adapter import _pair
from test_coach_query_serialization import EmptyParamsResult, _worker
from test_endpoint_feedback import Result
from test_log_arguments import SECRET
from test_query_arguments import _FILTER, _LABEL

from scripts import coach_dispatch as dispatch
from triage import (
    coach_experiment,
    grading_feedback,
    holmes_io,
    query_arguments,
    query_review,
    tool_evidence,
)
from triage import coach_feedback as feedback

V2 = feedback.ARGUMENT_MODE


def _added():
    baseline = list(dispatch._cases())
    cases = list(dispatch._cases(mode=V2))
    assert list(dispatch._cases(mode=feedback.MODE)) == baseline
    assert (len(baseline), sum(len(c[1]) for c in baseline)) == (9, 22)
    assert (len(cases), sum(len(c[1]) for c in cases)) == (11, 26)
    assert sum(needed for *_, needed in cases) == 10
    for case in baseline:
        cases.remove(case)
    assert len(cases) == 2
    return {query_review.TOOLS[case[0]]: case for case in cases}


def test_v2_only_adds_two_exact_repeats_of_an_unquoted_query_with_empty_parameters():
    extra = _added()
    assert set(extra) == {"table", "jq"}
    for kind, (_, schedule, result, needs_hint) in extra.items():
        assert needs_hint is True and len(schedule) == 2 and schedule[0] == schedule[1]
        assert result["status"] == "success" and result["params"] == {}
        with pytest.raises(json.JSONDecodeError):
            json.loads(schedule[0])
        problem = query_arguments.diagnose(kind, schedule[0])
        assert problem and problem.params["namespace"] == "boutique"
        assert problem.field in {"filter_pattern", "label_selector"}


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_each_added_case_yields_a_reversible_v2_receipt_and_a_plain_v1_zero(kind):
    name, schedule, result, _ = _added()[kind]
    request = {"id": "private-request", "function": {"name": name, "arguments": schedule[0]}}
    payload = result["data"]
    data = payload if isinstance(payload, str) else json.dumps(payload)
    call = EmptyParamsResult(request["id"], name, Result(result["status"], deepcopy(result["params"]), data))
    client, plain = deepcopy(call.to_client_dict()), call.to_llm_message()
    original = deepcopy((request, result))
    assert plain["content"].startswith(tool_evidence._META)
    issue = query_arguments.visible(request, plain)
    assert issue is not None and query_arguments.empty_receipt(request, plain, client)
    assert dispatch._existing(request, call) == plain
    shown = dispatch._existing(request, call, mode=V2)
    assert feedback.visible(request, shown, mode=V2) == (plain, True)
    note = feedback.hint(request, plain, mode=V2)
    assert note and shown == call.to_llm_message({feedback.KEY: note})
    for token in (issue.params[issue.field], request["id"], "boutique", _FILTER, _LABEL):
        assert token not in note
    assert feedback.KEY not in json.dumps(client)
    assert (request, result) == original and call.to_client_dict() == client and call.to_llm_message() == plain
    for mode, message, count in [(feedback.MODE, plain, 0), (V2, shown, 1)]:
        raw = dispatch._archive([(request, message, client)])
        raw[coach_experiment.MODE] = mode
        assert grading_feedback.verified_assignment(raw) == {
            coach_experiment.MODE: mode,
            coach_experiment.COUNT: count,
        }
        assert holmes_io.evidence_history(raw)[2] == plain


@pytest.mark.parametrize("kind", ["log", "query", "table"])
def test_existing_v1_hints_remain_byte_identical_under_the_new_option(kind):
    worker, call = _pair(kind)
    request = {"id": worker.id, "function": vars(worker.function)}
    saved = deepcopy((request, call.to_client_dict(), call.to_llm_message()))
    shown = dispatch._existing(request, call, mode=V2)
    assert shown == dispatch._existing(request, call)
    assert feedback.visible(request, shown, mode=V2) == (saved[-1], True)
    assert saved == (request, call.to_client_dict(), call.to_llm_message())


@pytest.mark.parametrize("damage", ["identity", "body", "client", "images"])
def test_malformed_stored_results_are_never_given_a_v2_annotation(damage):
    request, _, call = _worker("jq")
    if damage == "identity":
        request["id"] = "different"
    elif damage == "body":
        call.result.data = "private-body"
    elif damage == "client":
        call.result.name = "other-tool"
    else:
        call.result.images = ["private-image"]
    original = deepcopy((request, call.to_client_dict(), call.to_llm_message()))
    assert dispatch._existing(request, call, mode=V2) == original[-1]
    assert original == (request, call.to_client_dict(), call.to_llm_message())


@pytest.mark.parametrize("receipts_only", [False, True])
@pytest.mark.parametrize("arguments", [False, True])
def test_cli_forwards_only_explicit_options_writes_once_and_prints_only_the_summary(
    tmp_path, monkeypatch, capsys, receipts_only, arguments
):
    source = tmp_path / "not-opened"
    out = tmp_path / "report.json"
    argv = ["--source", str(source), "--out", str(out)]
    if receipts_only:
        argv.append("--receipts-only")
    if arguments:
        argv.append("--query-arguments")
    expected = "receipts" if receipts_only else "reproduce"
    report = {
        "synthetic": {"requests_per_arm": 26 if arguments else 22},
        "model_calls": 0,
        "mode": V2 if arguments else feedback.MODE,
    }
    calls = []

    def run(path, **kwargs):
        calls.append((path, kwargs))
        return report

    def unexpected(*args, **kwargs):
        pytest.fail("unexpected dispatch path")

    for name in ("receipts", "reproduce"):
        monkeypatch.setattr(dispatch, name, run if name == expected else unexpected)
    assert dispatch.main(argv) == 0
    saved = out.read_bytes()
    assert json.loads(saved) == report and json.loads(capsys.readouterr().out) == report["synthetic"]
    with pytest.raises(SystemExit) as exc:
        dispatch.main(argv)
    assert exc.value.code == 2 and out.read_bytes() == saved
    assert calls == [(source, {"mode": V2} if arguments else {})]


@pytest.mark.parametrize("receipts_only", [False, True])
def test_v2_errors_do_not_disclose_raw_input_or_create_a_report(tmp_path, monkeypatch, capsys, receipts_only):
    out = tmp_path / "absent.json"
    calls = []

    def fail(source, *, mode):
        calls.append((source, mode))
        raise ValueError(SECRET)

    for name in ("reproduce", "receipts"):
        monkeypatch.setattr(dispatch, name, fail)
    argv = ["--source", str(tmp_path), "--query-arguments", "--out", str(out)]
    if receipts_only:
        argv.append("--receipts-only")
    with pytest.raises(SystemExit) as exc:
        dispatch.main(argv)
    captured = capsys.readouterr()
    assert calls == [(tmp_path, V2)]
    assert exc.value.code == 2 and not out.exists() and not captured.out and SECRET not in captured.err
