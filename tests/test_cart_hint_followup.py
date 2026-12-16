"""Controlled archives only. Never inspect a real chat, query or grading key."""

import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_cart_experiment import tagged
from test_cart_hint_order import _parallel
from test_cart_retry_evidence import pair_pages
from test_cart_rpc_rejection import PRIVATE

from scripts import cart_hint_followup as cli
from scripts import cart_history_repro, log_arguments_repro, trajectory_cost
from triage import cart_experiment, cart_feedback, cart_hint_followup

NAME = trajectory_cost.FILES[0]
MODE = cart_experiment.MODE


def _save(folder, data, name=NAME):
    path = folder / name
    path.write_text(json.dumps(data), encoding="utf8")
    return path


def _empty():
    return {
        MODE: cart_feedback.MODE,
        "prompt_version": "v4",
        "tool_calls": [],
        "messages": [{"role": "assistant", "content": PRIVATE}],
        "result": PRIVATE,
    }


@pytest.mark.parametrize(
    "patch",
    [
        {"error": "private-failure"},
        {"record_only": True},
        {"result": PRIVATE},
        {"num_compactions": 1},
        {"metadata": {"finish_reason": "length"}},
        {MODE: None},
        {MODE: "private-mode"},
        {"prompt_version": "v3"},
        {cart_experiment.COUNT: 0},
        {"log_feedback_mode": None},
        {"endpoint_hint_count": 0},
        {"tool_calls": []},
        {"messages": []},
        {"conversation_history": []},
        {"exit": 1},
    ],
)
def test_inconsistent_archive_cannot_be_reported_as_no_action(patch):
    data = {**tagged(), **patch}
    with pytest.raises(ValueError, match="cannot verify cart hint history"):
        cart_hint_followup.audit(data)


@pytest.mark.parametrize("bad", [[], None, {}, 1, PRIVATE, {"messages": [True]}])
def test_wrong_input_types_have_one_fixed_diagnostic(bad):
    with pytest.raises(ValueError, match="^cannot verify cart hint history$"):
        cart_hint_followup.audit(bad)


@pytest.mark.parametrize(
    "damage", ["id", "alias", "metadata", "answer", "status", "arguments", "count", "role"]
)
def test_archive_corruption_is_not_a_negative_outcome(damage):
    data = tagged(*pair_pages())
    request, reply = data["messages"][2:4]
    if damage == "id":
        reply["tool_call_id"] = PRIVATE
    elif damage == "alias":
        data["conversation_history"] = deepcopy(data["messages"])
        data["conversation_history"][3]["content"] = PRIVATE
    elif damage == "metadata":
        reply["content"] = reply["content"].replace(cart_feedback._HINTS["quote"], PRIVATE)
    elif damage == "answer":
        data["tool_calls"][1]["result"]["data"] += PRIVATE
    elif damage == "status":
        data["tool_calls"][1]["result"]["status"] = "no_data"
    elif damage == "arguments":
        request["tool_calls"][0]["function"]["arguments"] = "{}"
    elif damage == "count":
        data["num_llm_calls"] += 1
    else:
        data["messages"].insert(0, {"role": PRIVATE, "content": PRIVATE})
    with pytest.raises(ValueError, match="cannot verify cart hint"):
        cart_hint_followup.audit(data)


@pytest.mark.parametrize("status", ["error", "no_data"])
def test_matching_second_request_does_not_imply_a_successful_reply(status):
    data = tagged(*pair_pages())
    result = data["tool_calls"][1]["result"]
    result.update(status=status, data="")
    data["messages"][3].update(status=status, content="unavailable")
    (row,) = cart_hint_followup.audit(data)
    assert row["match"] == "next_turn" and row["retry_call"] == 2
    assert row["outcome"] == "unverified" and "evidence" not in row


def test_a_new_completion_in_a_matching_query_is_incomparable():
    first, (params, body) = pair_pages()
    data = tagged(first, (params, body.replace("synthetic-0", "another-request")))
    source, followup = cart_hint_followup.audit(data)
    assert followup["kind"] == "quote"
    assert source["match"] == "next_turn" and source["outcome"] == "incomparable"
    assert "evidence" not in source


def test_multiple_new_hints_in_one_decision_are_not_multiple_actions(tmp_path):
    data = tagged(*pair_pages())
    _parallel(data, 0, reverse=True)
    report = cli.report(archive=_save(tmp_path, data))
    assert report["source"] == "archive"
    summary = report["summary"]
    assert summary["hints"] == 2 and summary["decisions_with_new_hints"] == 1
    assert summary["next_decision"] == {"final": 1}
    assert summary["ping_matches"] == {"issued_before_hint": 1}
    assert summary["retry_outcomes"] == {} and summary["comparisons_with_resolved"] == 0


def test_standalone_without_site_packages_exports_no_prose_or_tool_ids(tmp_path):
    path = _save(tmp_path, tagged(*pair_pages()))
    out = tmp_path / "redacted.json"
    command = [
        sys.executable,
        "-B",
        "-I",
        "-S",
        str(Path(cli.__file__).resolve()),
        "--archive",
        str(path),
        "--out",
        str(out),
    ]
    proc = subprocess.run(command, cwd=tmp_path, check=True, capture_output=True, timeout=15)
    saved = out.read_bytes()
    run = json.loads(saved)
    assert json.loads(proc.stdout) == {"source": "archive", **run["summary"]}
    assert run["summary"]["ping_matches"] == {"next_turn": 1}
    assert run["summary"]["retry_outcomes"] == {"compared": 1}
    assert run["summary"]["comparisons_with_resolved"] == 1
    assert run["checks"][0]["hints"][0]["evidence"]["by_rpc"] == {"shippingservice.GetQuote": 1}
    for secret in (PRIVATE, str(tmp_path), "exclude_filter", "request error", "tool_call_id", "metadata"):
        assert secret.encode() not in (proc.stdout + proc.stderr + saved)
    replay = subprocess.run(command, cwd=tmp_path, check=False, capture_output=True, timeout=15)
    assert replay.returncode == 2 and not replay.stdout and out.read_bytes() == saved


def test_mixed_archive_does_not_publish_a_partial_report(tmp_path, capsys):
    for name in trajectory_cost.FILES:
        _save(tmp_path, _empty(), name)
    report = cli.report(archive=tmp_path)
    assert report["summary"]["runs"] == 24 and report["summary"]["hints"] == 0
    last = _empty()
    del last[MODE]
    _save(tmp_path, last, trajectory_cost.FILES[-1])
    out = tmp_path / "absent"
    with pytest.raises(SystemExit) as exc:
        cli.main(["--archive", str(tmp_path), "--out", str(out)])
    streams = capsys.readouterr()
    assert exc.value.code == 2 and not out.exists() and not streams.out and PRIVATE not in streams.err


def test_simulation_is_explicit_and_cannot_be_mixed_with_recorded_actions(tmp_path, monkeypatch):
    path = _save(tmp_path, {"raw": PRIVATE})
    monkeypatch.setattr(trajectory_cost, "DEFAULT", path)
    monkeypatch.setattr(log_arguments_repro, "load", lambda _: SimpleNamespace(result_type=object))
    monkeypatch.setattr(cart_history_repro, "audit", lambda *_: (tagged(), {}))
    assert cli.report(simulate=tmp_path)["source"] == "simulated_headers_unchanged_actions"
    with pytest.raises(ValueError, match="choose one"):
        cli.report(archive=path, simulate=tmp_path)
    with pytest.raises(ValueError, match="choose one"):
        cli.report()
