"""Synthetic transcript and receipt checks; the model CLI is always mocked."""

import hashlib
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import checkout_resource_sessions as session
from scripts import harness_session as h
from triage import checkout_resource_reader as reader
from triage import harness_reader

PAGES = [f"同窗第{i}页" for i in range(1, 11)]
PROMPT = "请按需查询"
TEXT = "先查结算"
USAGE = {"tokens": 23, "output": 3, "cached": 7, "seconds": 1.25}


@pytest.fixture(autouse=True)
def cli(monkeypatch):
    monkeypatch.setattr(h.shutil, "which", lambda _: "fake-codex")
    run = Mock(side_effect=AssertionError("no model invocations"))
    monkeypatch.setattr(subprocess, "run", run)
    return run


def one(folder, audit=True):
    return session.one(folder, PROMPT, PAGES, audit=audit)


def request(folder, key, issued):
    args = {"issued": issued}
    data = harness_reader.receipt(folder, PAGES, {"name": "receipt", "arguments": args})
    item = {
        "type": "mcp_tool_call",
        "id": key,
        "server": "archive",
        "tool": "receipt",
        "arguments": args,
    }
    return [
        {"type": "item.started", "item": dict(item, status="in_progress")},
        {
            "type": "item.completed",
            "item": dict(
                item,
                status="failed" if data["isError"] else "completed",
                result={"content": data["content"], "structured_content": None},
            ),
        },
    ]


def batch(events):
    wrapper = {"type": "tool_call", "tool": "exec", "id": "outer"}
    return [
        {"type": "item.started", "item": wrapper},
        *events,
        {"type": "item.completed", "item": wrapper},
    ]


def turn(events):
    return [
        {"type": "thread.started"},
        {"type": "turn.started"},
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "phase": "commentary", "text": "只读"},
        },
        *events,
        {
            "type": "item.completed",
            "item": {
                "type": "agent_message",
                "phase": "final_answer",
                "text": h.encode({"text": TEXT}),
            },
        },
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 20, "cached_input_tokens": 7, "output_tokens": 3},
        },
    ]


def wire(events):
    return b"".join(h.encode(ev).encode() + b"\n" for ev in events)


def record(folder, events, status=0):
    h.put(
        folder / "input.json", {"prompt": PROMPT, "model": h.EXECUTOR, "effort": "high"}
    )
    h.put(folder / "replies.json", PAGES)
    h.put(folder / "schema.json", h.schema(text="string"))
    h.put(
        folder / "exit.json",
        {
            "elapsed": 1.25,
            "status": status,
            "args": h.digest(session.args_for(folder.resolve())),
        },
    )
    (folder / "events.jsonl").write_bytes(wire(events))


def test_isolated_session_zero_queries_and_no_relaunch(tmp_path, cli):
    folder = (tmp_path / "slot").resolve()
    original = h.arguments(folder, "gpt-6.2-sol", True)
    assert reader.TOOL is not harness_reader.TOOL
    assert "maximum" not in harness_reader.TOOL["inputSchema"]["properties"]["issued"]
    assert reader.TOOL["inputSchema"]["properties"]["issued"]["maximum"] == 10
    assert reader.TOOL["annotations"]["readOnlyHint"]
    assert "同窗" in reader.TOOL["description"]

    def run(cmd, *, cwd, stdout, stderr, input, timeout, check):
        assert cmd == [
            a.replace(h.READER.as_posix(), session.READER.as_posix()) for a in original
        ]
        assert session.READER.name == "checkout_resource_reader.py"
        assert 'model_reasoning_effort="high"' in cmd
        assert input == PROMPT.encode() and cwd == folder / "workspace"
        assert timeout == 300 and check is False
        assert h.get(folder / "schema.json") == h.schema(text="string")
        stdout.write(wire(turn([])))
        return SimpleNamespace(returncode=0)

    cli.side_effect = run
    answer, proof = one(folder, False)
    assert answer == TEXT and proof["calls"] == [] and not proof["issue"]
    assert one(folder, False) == one(folder) == (answer, proof)
    cli.assert_called_once()


@pytest.mark.parametrize("reverse_log", [True, False])
def test_request_order_differs_from_first_reply(tmp_path, reverse_log):
    pairs = {
        i: request(tmp_path, f"private-{i}", i)
        for i in ([9, 2] if reverse_log else [2, 9])
    }
    a, b = pairs[2], pairs[9]
    events = turn(batch([a[0], b[0], b[1], a[1]]))
    record(tmp_path, events)
    assert one(tmp_path) == (
        TEXT,
        {
            "status": 0,
            "events": hashlib.sha256(wire(events)).hexdigest(),
            "usage": USAGE,
            "issue": "",
            "calls": [
                {"issued": 2, "ok": True, "start": 4, "end": 7, "batch": 3},
                {"issued": 9, "ok": True, "start": 5, "end": 6, "batch": 3},
            ],
        },
    )


@pytest.mark.parametrize(
    "page,issued", [(True, None), ("4", None), (11, 11), (0, 0), (3, 3)]
)
def test_refused_and_repeated_requests_consume_slots(tmp_path, page, issued):
    events = request(tmp_path, "x", page) + request(tmp_path, "y", 3)
    record(tmp_path, turn(batch(events)))
    answer, proof = one(tmp_path)
    assert answer == TEXT and not proof["issue"]
    assert proof["calls"] == [
        {"issued": issued, "ok": issued == 3, "start": 4, "end": 5, "batch": 3},
        {"issued": 3, "ok": True, "start": 6, "end": 7, "batch": 3},
    ]


def test_no_enclosing_exec_and_excess_requests(tmp_path):
    events = [event for i in range(1, 4) for event in request(tmp_path, f"call-{i}", i)]
    record(tmp_path, turn(events))
    answer, proof = one(tmp_path)
    assert answer is None and proof["issue"] == "budget"
    assert [r["ok"] for r in proof["calls"]] == [True, True, False]
    assert [r["batch"] for r in proof["calls"]] == [3, 5, 7]


@pytest.mark.parametrize(
    "case",
    [
        "foreign",
        "orphan",
        "no_return",
        "extra_start",
        "duplicate_final",
        "late_call",
        "command",
        "args",
        "content",
        "wrong_order",
        "bad_log",
        "ledger_bool",
        "absent",
        "extra",
        "failed",
        "bad_status",
        "error",
        "non_chinese",
        "label",
        "extra_output",
    ],
)
def test_invalid_transcript_keeps_cost_and_is_never_replaced(tmp_path, cli, case):
    a, b = request(tmp_path, "a", 1), request(tmp_path, "b", 2)
    events = turn([*a, *b])
    if case == "foreign":
        a[0]["item"]["server"] = "elsewhere"
    elif case == "orphan":
        a[1]["item"]["id"] = "orphan"
    elif case == "no_return":
        del events[4]
    elif case == "extra_start":
        events.insert(3, a[0])
    elif case == "duplicate_final":
        events.insert(-1, events[-2])
    elif case == "late_call":
        events.insert(3, events.pop(-2))
    elif case == "command":
        events.insert(
            3, {"type": "item.completed", "item": {"type": "command_execution"}}
        )
    elif case == "args":
        a[1]["item"]["arguments"] = {"issued": True}
    elif case == "content":
        a[1]["item"]["result"]["content"][0]["text"] = PAGES[1]
    elif case == "wrong_order":
        events = turn([*b, *a])
    elif case in ("bad_log", "ledger_bool"):
        log = tmp_path / "1.json"
        data = h.get(log)
        if case == "bad_log":
            data["text"] = PAGES[1]
        else:
            data["issued"] = True
        log.write_text(h.encode(data), encoding="utf-8")
    elif case == "absent":
        (tmp_path / "1.json").unlink()
    elif case == "extra":
        h.put(tmp_path / "3.json", {})
    elif case == "failed":
        events.insert(3, {"type": "turn.failed"})
    elif case == "bad_status":
        a[1]["item"]["status"] = "failed"
    elif case == "error":
        a[1]["item"]["result"]["isError"] = True
    else:
        bad = {
            "non_chinese": {"text": "English"},
            "label": {"text": "猜测 FT02-r2"},
            "extra_output": {"text": TEXT, "other": 1},
        }
        events[-2]["item"]["text"] = h.encode(bad[case])
    record(tmp_path, events)
    answer, proof = one(tmp_path, False)
    assert answer is None and proof["issue"] and proof["usage"] == USAGE
    assert PAGES[0] not in h.encode(proof)
    cli.assert_not_called()


@pytest.mark.parametrize("metric", [True, -1, 21])
def test_invalid_cache(tmp_path, metric):
    events = turn([])
    events[-1]["usage"]["cached_input_tokens"] = metric
    record(tmp_path, events)
    answer, proof = one(tmp_path)
    assert answer is None and proof["usage"] == {} and proof["issue"] == "usage"


@pytest.mark.parametrize("status", [8, "timeout", 0])
def test_incomplete_attempt(tmp_path, cli, status):
    record(tmp_path, [], status)
    (tmp_path / "events.jsonl").write_bytes(b"truncated")
    answer, proof = one(tmp_path, False)
    assert answer is None and proof["status"] == status and proof["issue"]
    assert proof["events"] == hashlib.sha256(b"truncated").hexdigest()
    cli.assert_not_called()


def test_audit_missing_or_unfinished_slot(tmp_path, cli):
    folder = tmp_path / "absent"
    assert one(folder)[1]["issue"] == "missing" and not folder.exists()
    assert one(tmp_path, False)[1]["issue"] == "missing"
    cli.assert_not_called()


@pytest.mark.parametrize("filename", ["schema", "replies", "input", "library", "exit"])
def test_changed_inputs(tmp_path, filename):
    record(tmp_path, turn([]))
    data = (
        dict(h.get(tmp_path / "exit.json"), args="wrong") if filename == "exit" else {}
    )
    (tmp_path / f"{filename}.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        one(tmp_path)


@pytest.mark.parametrize(
    "pages",
    [[], PAGES[:-1], PAGES + ["new"], ["FT01-r2"] * 10, [""] * 10, ["x" * 12001] * 10],
)
def test_reject_unsafe_or_incomplete_input(tmp_path, cli, pages):
    with pytest.raises(ValueError):
        session.one(tmp_path / "slot", PROMPT, pages, audit=False)
    cli.assert_not_called()
