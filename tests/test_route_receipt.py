"""Synthetic route registrations and CLI audit. No model or cluster."""

import json
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import harness_session as h
from scripts import majority_session as session
from triage import nested_receipt
from triage import route_receipt as r

REPLIES = [{"ticket": c * 16, "text": f"材料 {c}"} for c in "abc"]
SHAPE = h.schema(view="integer", add="integer")
FINAL = {"view": 7, "add": 3}


def args(n):
    row = {
        "issued": n,
        "ticket": REPLIES[n - 1]["ticket"],
        "view": 8,
        "add": 3,
        "reason": "依据",
    }
    if n == 2:
        row.update(view=-1)
    elif n == 3:
        row.update(first=1, field="view")
    return row


def request(n, **changes):
    return {"name": "receipt", "arguments": {**args(n), **changes}}


def test_optional_defaults_and_no_error():
    assert nested_receipt.TOOL["inputSchema"]["properties"]["issued"]["enum"] == [1, 2]
    assert set(r.TOOL["inputSchema"]["required"]) == args(1).keys()
    for n in (1, 2, 3):
        a = dict(args(n), first=0, field="none", view=-1, add=-1)
        assert r.validate(a, a["ticket"], n)
    for first in (1, 2):
        for field in ("view", "add", "both"):
            a = dict(args(3), first=first, field=field)
            assert r.validate(a, a["ticket"], 3)


@pytest.mark.parametrize(
    "change",
    [
        {"issued": True},
        {"view": 1.0},
        {"add": False},
        {"view": -2},
        {"reason": ""},
        {"reason": " "},
        {"reason": "a\nb"},
        {"reason": "a" * 501},
        {"ticket": "b" * 16},
        {"unexpected": "x"},
        {"field": "add"},
        {"first": 1},
        {"first": False},
    ],
)
def test_failure_seals_following_receipts(tmp_path, change):
    for req in [request(1, **change), request(2), request(3), request(1)]:
        assert r.receipt(tmp_path, REPLIES, req) == {
            "content": [{"type": "text", "text": r.DENIED}],
            "isError": True,
        }


@pytest.mark.parametrize(
    "change",
    [
        {"first": None},
        {"first": 3},
        {"field": None},
        {"field": "none"},
        {"first": 0, "field": "none"},
        {"field": "other"},
        {"first": True},
    ],
)
def test_mark_required(change):
    a = {k: v for k, v in {**args(3), **change}.items() if v is not None}
    assert not r.validate(a, REPLIES[-1]["ticket"], 3)


def test_recheck_both_receipts_before_releasing_last_page(tmp_path):
    for n in (1, 2):
        assert not r.receipt(tmp_path, REPLIES, request(n))["isError"]
    (tmp_path / "1.json").write_text("{}", encoding="utf8")
    assert r.receipt(tmp_path, REPLIES, request(3))["isError"]


def test_missing_ledger_entry_cannot_restart_reader(tmp_path):
    h.put(tmp_path / "2.json", {})
    assert r.receipt(tmp_path, REPLIES, request(1))["isError"]
    assert not (tmp_path / "1.json").exists()


def test_isolated_stdio_with_restart(tmp_path):
    h.put(tmp_path / "replies.json", REPLIES)
    for n in (1, 2, 3):
        req = {"jsonrpc": "2.0", "id": n, "method": "tools/call", "params": request(n)}
        run = subprocess.run(
            [sys.executable, "-I", "-B", "-S", r.__file__, str(tmp_path)],
            cwd=tmp_path,
            input=json.dumps(req) + "\n",
            text=True,
            capture_output=True,
            check=True,
            timeout=10,
            encoding="utf8",
        )
        assert not run.stderr
        assert json.loads(run.stdout)["result"] == {
            "content": [{"type": "text", "text": REPLIES[n - 1]["text"]}],
            "isError": False,
        }
    assert r.receipt(tmp_path, REPLIES, request(3))["isError"]


def trace(folder):
    events = []
    for n in (1, 2, 3):
        reply = r.receipt(folder, REPLIES, request(n))
        assert not reply["isError"]
        item = {
            "type": "mcp_tool_call",
            "server": "archive",
            "tool": "receipt",
            "result": reply,
            "arguments": args(n),
        }
        events.append({"type": "item.completed", "item": item})
    final = {"type": "agent_message", "phase": "final_answer", "text": h.encode(FINAL)}
    events.append({"type": "item.completed", "item": final})
    events.append(
        {"type": "turn.completed", "usage": {"input_tokens": 12, "output_tokens": 3}}
    )
    return events


def one(folder, audit=False, replies=REPLIES):
    return session.one(folder, "首屏", replies, SHAPE, audit=audit, route=True)


@pytest.mark.parametrize(
    "fault",
    ["", "order", "early", "ledger", "content", "args", "missing", "extra", "denied"],
)
def test_cli_and_audit(tmp_path, monkeypatch, fault):
    folder = tmp_path / "run"

    def fake(cmd, **opts):
        assert "route_receipt.py" in str(cmd)
        events = trace(folder)
        third = events[2]["item"]
        if fault == "order":
            events[0], events[1] = events[1], events[0]
        elif fault == "early":
            events[2], events[3] = events[3], events[2]
        elif fault == "ledger":
            path = folder / "3.json"
            row = h.get(path)
            row["arguments"]["first"] = True
            path.write_text(h.encode(row), encoding="utf8")
        elif fault == "content":
            third["result"]["content"][0]["text"] = "错页"
        elif fault == "args":
            third["arguments"]["reason"] = "改动"
        elif fault == "missing":
            del events[2]
        elif fault == "extra":
            events.insert(2, events[2])
        elif fault == "denied":
            third["result"]["isError"] = True
        opts["stdout"].write(b"".join(h.encode(ev).encode() + b"\n" for ev in events))
        return SimpleNamespace(returncode=0)

    proc = Mock(side_effect=fake)
    monkeypatch.setattr(session.subprocess, "run", proc)
    result, proof = one(folder)
    assert result == (None if fault else (args(1), args(2), args(3), FINAL))
    assert proof["usage"]["tokens"] == 15
    assert one(folder, True) == one(folder) == (result, proof)
    proc.assert_called_once()
    if not fault:
        with pytest.raises(ValueError, match="receipt audit"):
            h.decode((folder / "events.jsonl").read_bytes(), folder, True)
        with pytest.raises(ValueError, match="session inputs"):
            one(folder, True, [*REPLIES[:2], dict(REPLIES[-1], text="换页")])


def test_distinct_tickets(tmp_path):
    for bad in (REPLIES[:2], [*REPLIES[:2], REPLIES[0]]):
        with pytest.raises(ValueError, match="invalid session"):
            one(tmp_path, True, bad)
