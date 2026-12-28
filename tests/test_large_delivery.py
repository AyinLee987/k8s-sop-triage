"""Validate the marked-row control without a live model, cluster, or original data."""

import json
import time

import pytest

from scripts import large_delivery as lab

MARKS = ["a" * 24, "b" * 24, "c" * 24]
PAGE = "\n".join("log" + str(i) for i in range(82))


def source():
    name = "frontend-pod"
    resources = {k: [] for k in lab.reader.view._KINDS}
    resources["pods"] = [
        {
            "metadata": {"name": name, "namespace": "demo"},
            "kind": "Pod",
            "spec": {"containers": [{"name": "server"}]},
        }
    ]
    return {
        "namespace": "demo",
        "ticket": "private",
        "resources": resources,
        "logs": {name + " server": PAGE},
        "start": "2026-01-01T00:00:00Z",
        "cut": "2026-01-01T00:09:00Z",
    }


def test_plan():
    assert len(set(lab.design().values())) == 18
    assert set(lab.design().values()) == {
        (app, arm, i)
        for app in lab.APPS
        for arm in ("full", "selected")
        for i in range(3)
    }


@pytest.mark.parametrize("arm", ["full", "selected"])
@pytest.mark.parametrize("k", [0, 1, 2])
def test_exact_stream(tmp_path, arm, k, monkeypatch):
    monkeypatch.setattr(lab.h.shutil, "which", lambda name: "codex")
    evidence, prompt, args, cmd, numbers, _ = lab.prepare(
        source(), tmp_path, ("frontend", arm, k), MARKS
    )
    assert all(m not in prompt and m not in str(args) for m in MARKS)
    assert "private" not in prompt
    assert numbers == [1 + k, 41 + k, 82 - k]
    reply = lab.reader.call(
        tmp_path,
        evidence,
        [],
        {"name": "inspect", "arguments": cmd},
        time.monotonic_ns(),
    )
    assert not reply["isError"]
    body = reply["content"][0]["text"]
    assert len(body.splitlines()) == (3 if arm == "selected" else 82)
    observed = body if arm == "selected" else body.replace(MARKS[1], "")
    item = {
        "type": "mcp_tool_call",
        "tool": "inspect",
        "id": "x",
        "arguments": cmd,
        "server": "oncall",
        "status": "in_progress",
    }
    answer = {
        "rows": [{"line": n, "mark": m} for n, m in zip(numbers, MARKS, strict=True)]
    }
    log = [
        {"type": "item.started", "item": item},
        {
            "type": "item.completed",
            "item": {
                **item,
                "result": {"content": [{"type": "text", "text": observed}]},
                "status": "completed",
            },
        },
        {
            "type": "item.completed",
            "item": {
                "type": "agent_message",
                "phase": "final_answer",
                "text": json.dumps(answer),
            },
        },
        {"type": "turn.completed", "usage": {"input_tokens": 100}},
    ]
    raw = "\n".join(map(json.dumps, log)).encode()
    score = lab.check(tmp_path, evidence, cmd, numbers, MARKS, raw, 0)
    assert not score["issues"]
    assert score["exact"] == "111"
    assert score["mcp_marks"] == ("111" if arm == "selected" else "101")
    assert score["same"] == int(arm == "selected")
    assert all(m not in str(score) for m in MARKS)
    lab.reader.call(
        tmp_path,
        evidence,
        [lab.h.get(tmp_path / "1.json")],
        {"name": "inspect", "arguments": cmd},
        time.monotonic_ns(),
    )
    assert (
        "wrong_call"
        in lab.check(tmp_path, evidence, cmd, numbers, MARKS, raw, 0)["issues"]
    )


@pytest.mark.parametrize(
    "invalid",
    ["impossible", "null", '{"rows":[1]}', '{"rows":[{"line":true,"mark":"a"}]}'],
)
def test_invalid(invalid):
    assert lab.exact(invalid, [1, 2, 3], MARKS) == "???"


def test_avoid_artificial_identifier(monkeypatch):
    values = iter(["1" * 24, "b" * 24])
    monkeypatch.setattr(lab.secrets, "token_hex", lambda _: next(values))
    assert lab.new_mark() == "b" * 24


def test_reject_collision():
    for page in (PAGE + lab.MARK, PAGE + MARKS[0]):
        with pytest.raises(ValueError):
            lab.mark(page, 1, MARKS)
