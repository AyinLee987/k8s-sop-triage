"""Synthetic handoffs and simulated CLI events only."""

import hashlib
import json
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import harness_session as h
from scripts import majority_session, shift_session
from triage import route_receipt
from triage import shift_receipt as reader

REPLIES = [{"ticket": key * 16, "text": f"回执 {key}"} for key in "abc"]
SHAPE = h.schema(summary="string")
FINAL = {"summary": "保持原判断"}


def args(i):
    return {
        "issued": i,
        "ticket": REPLIES[i - 1]["ticket"],
        "note": f"第{i}次\n依据待查。",
    }


def params(i):
    return {"name": "receipt", "arguments": args(i)}


def test_no_protocol_leakage():
    assert majority_session.route_receipt is route_receipt
    assert shift_session._session.route_receipt is reader
    assert reader.TOOL is not route_receipt.TOOL
    assert "view" in route_receipt.TOOL["inputSchema"]["properties"]
    assert "note" not in route_receipt.TOOL["inputSchema"]["properties"]
    schema = reader.TOOL["inputSchema"]
    assert set(schema["properties"]) == set(schema["required"]) == set(args(1))
    assert not schema["additionalProperties"]
    assert all(
        k not in reader.TOOL["description"] for k in ("复核", "调用方", "修订", "回指")
    )
    assert not route_receipt.validate(args(1), REPLIES[0]["ticket"], 1)


@pytest.mark.parametrize("n", [1, 2, 3])
@pytest.mark.parametrize("size", [1, 260, 261, 1600])
def test_note_limit_separate_from_grading(n, size):
    a = {**args(n), "note": "核" * size}
    assert reader.validate(a, a["ticket"], n)


@pytest.mark.parametrize(
    "bad",
    [
        {"note": ""},
        {"note": "\n  "},
        {"note": "a" * 260},
        {"note": None},
        {"note": "甲" * 1601},
        {"issued": True},
        {"issued": 1.0},
        {"issued": 2},
        {"ticket": "G" * 16},
        {"ticket": "a" * 15},
        {"ticket": "b" * 16},
        {"first": 0},
    ],
)
def test_invalid_attempt_locks_all_later_replies(tmp_path, bad):
    first = params(1)
    first["arguments"].update(bad)
    for attempt in [first, params(2), params(3), params(1)]:
        assert reader.receipt(tmp_path, REPLIES, attempt) == {
            "isError": True,
            "content": [{"type": "text", "text": reader.DENIED}],
        }


def test_stdio_keeps_exact_multiline_notes_across_restarts(tmp_path):
    h.put(tmp_path / "replies.json", REPLIES)
    (tmp_path / "route_receipt.py").write_text("raise RuntimeError", encoding="utf8")
    for i in (1, 2, 3):
        request = {
            "jsonrpc": "2.0",
            "id": i,
            "method": "tools/call",
            "params": params(i),
        }
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-S", reader.__file__, str(tmp_path)],
            cwd=tmp_path,
            input=json.dumps(request) + "\n",
            timeout=10,
            check=True,
            capture_output=True,
            encoding="utf8",
        )
        assert not proc.stderr
        assert json.loads(proc.stdout)["result"] == {
            "isError": False,
            "content": [{"type": "text", "text": REPLIES[i - 1]["text"]}],
        }
        assert h.get(tmp_path / f"{i}.json")["arguments"] == args(i)
    assert reader.receipt(tmp_path, REPLIES, params(3))["isError"]


def events(folder):
    rows = []
    for n in (1, 2, 3):
        result = reader.receipt(folder, REPLIES, params(n))
        assert not result["isError"]
        item = {
            "type": "mcp_tool_call",
            "tool": "receipt",
            "server": "archive",
            "arguments": args(n),
            "result": result,
        }
        rows.append({"type": "item.completed", "item": item})
    rows.append(
        {
            "type": "item.completed",
            "item": {
                "type": "agent_message",
                "phase": "final_answer",
                "text": h.encode(FINAL),
            },
        }
    )
    rows.append(
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 12, "output_tokens": 3, "cached_input_tokens": 2},
        }
    )
    return rows


def one(folder, *, audit=False):
    return shift_session.one(folder, "首屏", REPLIES, SHAPE, audit=audit)


@pytest.mark.parametrize(
    "fault",
    [
        "",
        "ledger",
        "arguments",
        "wrong_tool",
        "wrong_reply",
        "early",
        "order",
        "missing",
        "extra",
        "denied",
    ],
)
def test_session_verifies_transcript_and_reuses_attempt(tmp_path, monkeypatch, fault):
    folder = tmp_path / "attempt"

    def fake(command, **opts):
        (cfg,) = [x for x in command if x.startswith("mcp_servers.archive.args=")]
        assert json.loads(cfg.split("=", 1)[1]) == [
            "-I",
            "-B",
            "-S",
            reader.__file__.replace("\\", "/"),
            folder.resolve().as_posix(),
        ]
        rows = events(folder)
        last = rows[2]["item"]
        if fault == "ledger":
            path = folder / "1.json"
            rec = h.get(path)
            rec["arguments"]["note"] = "换稿"
            path.write_text(h.encode(rec), encoding="utf8")
        elif fault == "arguments":
            last["arguments"]["issued"] = 3.0
        elif fault == "wrong_tool":
            last["tool"] = "other"
        elif fault == "wrong_reply":
            last["result"]["content"][0]["text"] = "换页"
        elif fault == "early":
            rows[3], rows[2] = rows[2], rows[3]
        elif fault == "order":
            rows[1], rows[0] = rows[0], rows[1]
        elif fault == "missing":
            del rows[2]
        elif fault == "extra":
            rows.insert(1, rows[0])
        elif fault == "denied":
            last["result"]["isError"] = True
        opts["stdout"].write(b"".join(h.encode(item).encode() + b"\n" for item in rows))
        return SimpleNamespace(returncode=0)

    invocations = Mock(side_effect=fake)
    monkeypatch.setattr(h.shutil, "which", lambda name: "mock-cli")
    monkeypatch.setattr(subprocess, "run", invocations)
    received, proof = one(folder)
    assert received == (None if fault else (args(1), args(2), args(3), FINAL))
    assert proof["usage"]["tokens"] == 15 and proof["status"] == 0
    assert (
        proof["events"]
        == hashlib.sha256((folder / "events.jsonl").read_bytes()).hexdigest()
    )
    assert one(folder, audit=True) == one(folder) == (received, proof)
    with pytest.raises(ValueError, match="inputs changed"):
        shift_session.one(folder, "另一屏", REPLIES, SHAPE, audit=True)
    invocations.assert_called_once()


def test_reject_duplicate_tickets_or_labelled_content_before_launch(
    tmp_path, monkeypatch
):
    proc = Mock(side_effect=AssertionError("no CLI"))
    monkeypatch.setattr(subprocess, "run", proc)
    for prompt, replies in [("首屏", [REPLIES[0]] * 3), ("FL01-r1", REPLIES)]:
        with pytest.raises(ValueError):
            shift_session.one(tmp_path / "attempt", prompt, replies, SHAPE, audit=False)
    proc.assert_not_called()
