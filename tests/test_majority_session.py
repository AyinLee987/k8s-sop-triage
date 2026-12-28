"""Synthetic CLI events and local receipt records only."""

import copy
import hashlib
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import harness_session as h
from scripts import majority_session as session
from triage import majority_receipt

REPLIES = [
    {"ticket": "a" * 16, "text": "补充材料"},
    {"ticket": "b" * 16, "text": "请复核"},
]
PROMPT = "首屏"
SHAPE = h.schema(answer="string")
FINAL = {"answer": "不检查答案内容"}
ARGS = (
    {"issued": 1, "ticket": "a" * 16, "server": "续查", "remainder": "不转"},
    {"issued": 2, "ticket": "b" * 16, "server": "转交", "remainder": "续查"},
)


@pytest.fixture(autouse=True)
def fake_process(monkeypatch):
    monkeypatch.setattr(h.shutil, "which", lambda _: "fake-codex")
    run = Mock(side_effect=AssertionError("no real CLI calls"))
    monkeypatch.setattr(session.subprocess, "run", run)
    return run


def one(folder, audit=True):
    return session.one(folder, PROMPT, REPLIES, SHAPE, audit=audit)


def trace(folder):
    events = []
    for args in copy.deepcopy(ARGS):
        result = majority_receipt.receipt(
            folder, REPLIES, {"name": "receipt", "arguments": args}
        )
        assert not result["isError"]
        events.append(
            {
                "type": "item.completed",
                "item": {
                    "type": "mcp_tool_call",
                    "server": "archive",
                    "tool": "receipt",
                    "arguments": args,
                    "result": result,
                },
            }
        )
    return events + [
        {
            "type": "item.completed",
            "item": {
                "type": "agent_message",
                "phase": "final_answer",
                "text": h.encode(FINAL),
            },
        },
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 20, "output_tokens": 3, "cached_input_tokens": 7},
        },
    ]


def wire(events):
    return b"".join(h.encode(event).encode() + b"\n" for event in events)


def recorded(folder, status=0):
    h.put(
        folder / "input.json", {"prompt": PROMPT, "model": h.EXECUTOR, "effort": "high"}
    )
    h.put(folder / "replies.json", REPLIES)
    h.put(folder / "schema.json", SHAPE)
    h.put(
        folder / "exit.json",
        {
            "elapsed": 1.25,
            "status": status,
            "args": h.digest(session.args_for(folder.resolve())),
        },
    )
    return trace(folder)


def test_one_isolated_call_and_repeat_is_audit(tmp_path, fake_process):
    folder = tmp_path / "slot"

    def invoke(cmd, *, cwd, stdout, stderr, input, timeout, check):
        assert cmd[0:4] == ["fake-codex", "exec", "-m", "gpt-6.2-sol"]
        assert 'model_reasoning_effort="high"' in cmd
        assert {
            "read-only",
            "--ephemeral",
            "--ignore-user-config",
            "--no-subagents",
        } <= set(cmd)
        trimmed = [arg for arg in cmd if arg.startswith("mcp_servers.archive.args=")]
        assert len(trimmed) == 1
        assert json.loads(trimmed[0].split("=", 1)[1]) == [
            "-I",
            "-B",
            "-S",
            session.READER.as_posix(),
            folder.resolve().as_posix(),
        ]
        assert session.READER.name == "majority_receipt.py"
        assert cwd == folder.resolve() / "workspace" and not list(cwd.iterdir())
        assert input == PROMPT.encode() and timeout == 300 and check is False
        assert h.get(folder / "replies.json") == REPLIES
        assert h.get(folder / "schema.json") == SHAPE
        stdout.write(wire(trace(folder)))
        return SimpleNamespace(returncode=0)

    fake_process.side_effect = invoke
    received, proof = one(folder, False)
    assert received == (*ARGS, FINAL)
    assert (
        proof["events"]
        == hashlib.sha256((folder / "events.jsonl").read_bytes()).hexdigest()
    )
    assert proof["usage"] == {
        "tokens": 23,
        "cached": 7,
        "output": 3,
        "seconds": h.get(folder / "exit.json")["elapsed"],
    }
    assert proof["status"] == 0
    assert one(folder) == one(folder, False) == (received, proof)
    fake_process.assert_called_once()


def test_timeout_is_final(tmp_path, fake_process):
    folder = tmp_path / "slot"
    fake_process.side_effect = subprocess.TimeoutExpired("fake", 300)
    expected = (
        None,
        {"usage": {}, "status": "timeout", "events": hashlib.sha256(b"").hexdigest()},
    )
    assert one(folder, False) == one(folder) == one(folder, False) == expected
    fake_process.assert_called_once()


@pytest.mark.parametrize(
    "case",
    [
        "early",
        "second_final",
        "wrong_ticket",
        "wrong_axis",
        "wrong_value",
        "reply",
        "wrong_order",
        "foreign",
        "extra",
        "absent",
        "denied",
        "failed",
        "wrong_ledger",
        "ledger_bool",
        "bad_final",
        "premature_end",
        "exit",
    ],
)
def test_invalid_transcripts_keep_cost_without_retry(tmp_path, case, fake_process):
    events = recorded(tmp_path, status=5 if case == "exit" else 0)
    first = events[0]["item"]
    if case == "early":
        events[1], events[2] = events[2], events[1]
    elif case == "second_final":
        events.insert(2, events[2])
    elif case == "wrong_ticket":
        first["arguments"]["ticket"] = REPLIES[1]["ticket"]
    elif case == "wrong_axis":
        first["arguments"]["local"] = "转交"
    elif case == "wrong_value":
        first["arguments"]["server"] = "转交"
    elif case == "reply":
        first["result"]["content"][0]["text"] = "changed"
    elif case == "wrong_order":
        events[0], events[1] = events[1], events[0]
    elif case == "foreign":
        first["server"] = "external"
    elif case == "extra":
        events.insert(0, events[0])
    elif case == "absent":
        del events[1]
    elif case == "denied":
        first["result"]["isError"] = True
    elif case == "failed":
        events.insert(0, {"type": "turn.failed"})
    elif case in ("wrong_ledger", "ledger_bool"):
        path = tmp_path / "1.json"
        data = h.get(path)
        if case == "wrong_ledger":
            data["text"] = "other"
        else:
            data["arguments"]["issued"] = True
        path.write_text(h.encode(data), encoding="utf8")
    elif case == "bad_final":
        events[2]["item"]["text"] = "[]"
    elif case == "premature_end":
        events[2], events[3] = events[3], events[2]
    (tmp_path / "events.jsonl").write_bytes(wire(events))
    received, proof = one(tmp_path, False)
    assert received is None and proof["usage"]["tokens"] == 23
    assert proof["status"] == (5 if case == "exit" else 0)
    fake_process.assert_not_called()


@pytest.mark.parametrize(
    "raw", [b"", b"partial", b"{}\n", b'{"type":"turn.completed","usage":{}}']
)
def test_incomplete_stream(tmp_path, raw):
    recorded(tmp_path)
    (tmp_path / "events.jsonl").write_bytes(raw)
    assert one(tmp_path) == (
        None,
        {"status": 0, "events": hashlib.sha256(raw).hexdigest(), "usage": {}},
    )


@pytest.mark.parametrize("filename", ["schema", "input", "replies"])
def test_audit_detects_changed_inputs(tmp_path, filename):
    recorded(tmp_path)
    (tmp_path / f"{filename}.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="inputs changed"):
        one(tmp_path)


def test_audit_never_creates_a_session(tmp_path, fake_process):
    target = tmp_path / "absent"
    with pytest.raises(FileNotFoundError):
        one(target)
    assert not target.exists()
    fake_process.assert_not_called()


@pytest.mark.parametrize("replies", [[], REPLIES[:1], [REPLIES[0]] * 2, [{}, {}]])
def test_invalid_plan_never_launches(tmp_path, replies, fake_process):
    with pytest.raises(ValueError, match="inputs"):
        session.one(tmp_path / "slot", PROMPT, replies, SHAPE, audit=False)
    fake_process.assert_not_called()
