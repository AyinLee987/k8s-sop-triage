"""Only synthetic pending messages. Scripted follow-ups are unavailable at issue time."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_dispatch_response import _Model
from test_endpoint_dispatch_repro import _jq
from test_tool_intervention import _include_refusal, _log_reply, _runtime

from scripts import tool_preflight as study

trial = study.trial


def _model(message):
    return _Model(
        **{
            **message,
            "tool_calls": [_Model(**{**q, "function": _Model(**q["function"])}) for q in message["tool_calls"]],
        }
    )


@pytest.fixture
def execute(monkeypatch):
    return _executor(monkeypatch)


def _executor(monkeypatch):
    _include_refusal(monkeypatch)
    api = _runtime()
    monkeypatch.setattr(study.pool, "_model", _model)
    monkeypatch.setattr(trial, "_send_log", _log_reply)
    return lambda turns, **kwargs: trial._execute(api, _jq, turns, **kwargs)


def test_before_dispatch_recovery_is_measured_from_actual_paired_receipts(execute):
    report = study._study(execute, trial._CASES)
    old, new = (report["summary"][k] for k in ("original", "adopt"))
    assert old["batches"] == new["batches"] == 17
    assert old["calls"] == new["calls"] == 22
    assert old["complete"] == 2 and new["complete"] == 4
    assert new["recovered"] == 2 and not new["lost"] and new["initially_incomplete"] == 7
    assert old["query"] == new["query"] == 4
    assert (old["log"], new["log"]) == (4, 9)
    assert (old["warnings"], old["review_only"], old["repeat_notices"]) == (14, 7, 0)
    assert (new["warnings"], new["review_only"], new["repeat_notices"]) == (16, 9, 2)
    assert new["edits"] == new["candidates"] == 7
    for name, pair in report["cases"].items():
        expected = int(name in {"log_recovered", "both_recovered"})
        assert pair["adopt"]["repeat_notices"] == expected
        assert pair["adopt"]["warnings"] == pair["original"]["warnings"] + expected
        assert pair["adopt"]["review_only"] == pair["original"]["review_only"] + expected
    assert old["blocked"] == 0 and new["blocked"] == 2
    for name, pair in report["cases"].items():
        _, control = execute(trial._CASES[name])
        assert all(pair["original"][k] == v for k, v in control.items())
    assert {
        name
        for name, row in report["cases"].items()
        if not row["original"]["complete_from"] and row["adopt"]["complete_from"]
    } == {"log_only", "query_recovered"}
    assert report["cases"]["clean"]["original"] == report["cases"]["clean"]["adopt"]
    text = json.dumps(report)
    assert all(
        s not in text
        for s in ("synthetic-", "addresses", "192.0.2.", "2001:db8", "filter", "tool_call", trial._LINE)
    )


def test_the_same_prefix_does_not_see_future_repairs_or_archive(execute):
    seen = []

    def choose(prefix):
        seen.append(deepcopy(prefix))
        assert prefix[-1]["role"] == "assistant"
        assert all("result" not in item for item in prefix)
        return prefix[-1]

    for name in ("serial", "both_recovered", "parallel"):
        execute(trial._CASES[name], choose=choose)
    assert [len(p) for p in seen] == [1, 3, 1, 3, 5, 1]
    assert seen[:2] == seen[2:4]
    assert len(seen[-1][0]["tool_calls"]) == 2
    assert not any(msg["role"] == "tool" for msg in seen[-1])


@pytest.mark.parametrize("damage", ["peer", "text", "id", "tool", "role", "add", "remove", "order", "metadata"])
def test_disallow_unplanned_edits_before_either_peer_runs(monkeypatch, execute, damage):
    def refuse(*args, **kwargs):
        pytest.fail("invalid batch reached a tool")

    monkeypatch.setattr(trial, "_send_log", refuse)
    monkeypatch.setattr(trial, "_send_query", refuse)

    def choose(prefix):
        msg = prefix[-1]
        calls = msg["tool_calls"]
        if damage == "peer":
            calls[1] = trial._request(2, "query_error")
        elif damage == "text":
            calls[0]["function"]["arguments"] += " "
        elif damage == "id":
            calls[1]["id"] = "other"
        elif damage == "tool":
            calls[1]["function"]["name"] = "other"
        elif damage == "role":
            msg["role"] = "tool"
        elif damage == "add":
            calls.append(calls[0])
        elif damage == "remove":
            calls.pop()
        elif damage == "order":
            calls.reverse()
        else:
            msg["extra"] = True
        return msg

    with pytest.raises(ValueError):
        execute(trial._CASES["clean"], choose=choose)


def test_no_overwrite_or_tool_loading(tmp_path, monkeypatch):
    path = tmp_path / "report.json"
    path.write_bytes(b"keep")
    monkeypatch.setattr(study, "reproduce", lambda *_: pytest.fail("loaded tools"))
    with pytest.raises(SystemExit) as exc:
        study.main(["--source", "none", "--jq", "none", "--out", str(path)])
    assert exc.value.code == 2 and path.read_bytes() == b"keep"
