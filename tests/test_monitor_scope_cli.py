"""An explicit completed-prefix mode, independent of the pending-assistant protocol."""

from __future__ import annotations

import io
import json
import subprocess
import sys

import pytest
from test_decision_stream import Sink
from test_dispatch_review_cli import _CLI
from test_log_claim import _page
from test_log_recheck import POD, _row
from test_monitor_log_scope import _case

from scripts import decision_stream
from triage import monitor_log_scope

_FLAG = "--monitor-scope"


def _line(messages):
    return (json.dumps(messages, ensure_ascii=False) + "\n").encode()


def _child(tmp_path, args, wire):
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-S", str(_CLI), *args],
        input=wire,
        capture_output=True,
        check=False,
        cwd=tmp_path,
        timeout=30,
    )
    assert not list(tmp_path.iterdir())
    for marker in (POD, "private", "http.req", "2025-", "用户反馈", "tool_call", "前端日志原文"):
        assert marker not in (result.stdout + result.stderr).decode()
    return result


def test_public_line_contract_is_independent_and_does_not_consume_an_answer(tmp_path):
    data = _case([_page(), _row("empty")], [_page(200)], reverse=True)
    no_stats = data[1:4]
    stale = data[:4] + [{"role": "assistant", "content": "private"}]
    cases = [data[:4], data[:3], data, no_stats, stale, data[:4]]
    result = _child(tmp_path, ["--jsonl", _FLAG], b"".join(map(_line, cases)))
    assert result.returncode == 0 and not result.stderr
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert rows == [{"sequence": i, "review": monitor_log_scope.inspect(m)} for i, m in enumerate(cases, 1)]
    assert [r["review"]["state"] for r in rows] == [
        "check_scope",
        "invalid",
        "no_verified_excess",
        "unavailable",
        "invalid",
        "check_scope",
    ]
    assert rows[2]["review"] == {
        "version": 1,
        "through_turn": 2,
        "state": "no_verified_excess",
        "monitor_5xx": 0,
        "visible_5xx": 0,
    }
    original = _child(tmp_path, ["--jsonl"], _line(data[:4]))
    assert json.loads(original.stdout)["review"]["state"] == "invalid"


@pytest.mark.parametrize(
    "options",
    [
        ["--learn"],
        ["--stdin"],
        ["--jsonl", "--address-states"],
        ["--jsonl", "--json"],
        ["--jsonl", "--turn", "1"],
        ["--jsonl", "--compare-replies"],
        ["--jsonl", "--answer-format"],
    ],
)
def test_do_not_combine_incompatible_inputs(tmp_path, options):
    result = _child(tmp_path, [*options, _FLAG], _line(_case([_page()])))
    assert result.returncode == 2 and not result.stdout


@pytest.mark.parametrize(
    "bad", [b"[NaN]", b'{"messages":[]}', b'[{"role":"tool","role":"user"}]', b"\xff", b"\t", b"[1e9999]"]
)
def test_invalid_message_and_oversized_record_are_not_joined_to_the_next_line(bad):
    ok = _line(_case([_page()]))
    sink = Sink()
    stream = io.BytesIO(ok + bad + b"\n" + b" " * len(ok) + ok + ok)
    assert decision_stream.serve(stream, sink, monitor_scope=True, limit=len(ok)) == 0
    rows = [json.loads(w) for w in sink.getvalue().splitlines()]
    assert [x["sequence"] for x in rows] == [1, 2, 3, 4]
    assert [x["review"]["state"] for x in rows] == ["check_scope", "invalid", "invalid", "check_scope"]
    assert len(sink.ends) == 4


@pytest.mark.parametrize("option", [1, "yes", [], None])
def test_direct_server_requires_explicit_mode(option):
    with pytest.raises(ValueError):
        decision_stream.serve(io.BytesIO(), Sink(), limit=20, monitor_scope=option)


@pytest.mark.parametrize(
    "bad", ["none", "sequence", "ordinal_bool", "more", "less", "mixed", "stderr", "advice"]
)
def test_stream_trial_compares_each_public_field_and_sequence(bad, monkeypatch):
    from types import SimpleNamespace

    from scripts import monitor_log_audit as audit

    data = _case([_page()], [_page(200)])
    lines = []
    timeline = audit._timeline(iter(data), capture=lines)
    rows = [
        {"sequence": i, "review": monitor_log_scope.inspect(json.loads(line))}
        for i, line in enumerate(lines, 1)
    ]
    if bad == "sequence":
        rows.reverse()
    elif bad == "ordinal_bool":
        rows[0]["sequence"] = True
    elif bad == "more":
        rows.append(rows[0])
    elif bad == "less":
        rows.pop()
    elif bad == "mixed":
        rows[1]["review"] = rows[0]["review"]
    elif bad == "advice":
        rows[0]["review"]["advice"] += "changed"

    def run(command, **options):
        assert command[-2:] == ["--jsonl", _FLAG]
        assert options["input"] == b"".join(lines)
        return SimpleNamespace(stdout=b"".join(map(_line, rows)), stderr=b"warning" if bad == "stderr" else b"")

    monkeypatch.setattr(audit.subprocess, "run", run)
    if bad == "none":
        result = audit._stream(lines, timeline)
        assert result["equal"] == 2 and result["check_scope"] == result["no_verified_excess"] == 1
        assert result["input_bytes"] == sum(map(len, lines))
    else:
        with pytest.raises(ValueError):
            audit._stream(lines, timeline)
