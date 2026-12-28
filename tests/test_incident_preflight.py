"""Gate the paged study with a replay and the exact observed public footer."""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts import incident_preflight as gate


def sample():
    resources = {kind: [] for kind in gate.study.reader.view._KINDS}
    logs = {}
    for app in gate.SERVICES:
        name = app + "-1"
        resources["pods"].append(
            {
                "kind": "Pod",
                "metadata": {"namespace": "shop", "name": name},
                "spec": {"containers": [{"name": "server"}]},
            }
        )
        logs[name + " server"] = "\n".join(str(i) + " hello" for i in range(160))
    return {
        "resources": resources,
        "logs": logs,
        "ticket": "ticket",
        "namespace": "shop",
        "start": "2026-06-01T00:00:00Z",
        "cut": "2026-06-01T00:01:00Z",
    }


def test_walk(monkeypatch):
    monkeypatch.setattr(gate.pages, "LIMIT_BYTES", 180)
    src = sample()
    counts, examples = gate.plan(src)
    assert min(counts) > 1
    for k in src["logs"]:
        pages = list(gate.walk(src, k))
        assert all(len(body.encode()) <= 180 for _, body, _ in pages)
    for size, _, body in examples.values():
        assert size > 0 and "# oncall-page" in body


def test_real_wire(tmp_path, monkeypatch):
    src = sample()
    src["logs"]["frontend-1 server"] = "\n".join(
        "hello" + "测" * 300 for _ in range(650)
    )
    gate.h.put(tmp_path / "source.json", src)
    gate.h.put(tmp_path / "clock.json", {"start_ns": time.monotonic_ns()})
    args = {"command": "logs frontend-1 server"}
    ok, text, meta = gate.pages.describe(src, args)
    assert ok and meta["next_args"]
    payload = {
        "id": 1,
        "method": "tools/call",
        "params": {"name": "inspect", "arguments": args},
    }
    proc = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-S",
            str(Path(gate.study.reader.__file__).resolve()),
            str(tmp_path),
            "--paged",
        ],
        input=json.dumps(payload).encode() + b"\n",
        timeout=10,
        capture_output=True,
        check=True,
    )
    output = json.loads(proc.stdout)["result"]
    assert output["content"][0]["text"] == text
    base = {
        "id": "x",
        "server": "oncall",
        "tool": "inspect",
        "type": "mcp_tool_call",
        "arguments": args,
        "status": "in_progress",
    }

    def events(result, footer):
        data = [
            {"type": "item.started", "item": base},
            {
                "type": "item.completed",
                "item": {**base, "result": result, "status": "completed"},
            },
            {
                "type": "item.completed",
                "item": {
                    "type": "agent_message",
                    "text": json.dumps({"footer": footer}),
                },
            },
            {"type": "turn.completed", "usage": {"input_tokens": 11}},
        ]
        return "\n".join(map(json.dumps, data)).encode()

    footer = text.splitlines()[-1]
    for response, last, expected in [
        (output, footer, True),
        (output, "wrong", False),
        ({"content": [{"type": "text", "text": footer}]}, footer, False),
    ]:
        record = gate.check(tmp_path, src, args, text, events(response, last), 0)
        assert record["verified"] == expected
    with pytest.raises(ValueError):
        list(gate.study.reader.replay(tmp_path, src))
    assert gate.study.PAGE_HELP in gate.study.prompt_for(src, True)
    assert gate.study.PAGE_HELP not in gate.study.prompt_for(src, False)
    monkeypatch.setattr(gate.h.shutil, "which", lambda name: "codex")
    assert "--paged" in " ".join(gate.study.cli(tmp_path, paged=True))


def test_gate(tmp_path, monkeypatch):
    src = sample()
    src["logs"].update({str(n): "demo" for n in range(13)})
    checks = [
        {
            "app": app,
            "verified": True,
            "receipt": True,
            "footer": True,
            "return_code": 0,
            "issues": [],
        }
        for app in gate.SERVICES
    ]
    path = tmp_path / "preflight.json"
    monkeypatch.setattr(
        gate.study, "start", lambda s, r, paged: (r / "ok").write_text(str(paged))
    )
    for flag in (False, True):
        checks[1]["footer"] = flag
        path.write_text(
            json.dumps(
                {
                    "source": gate.h.digest(src),
                    "results": {"checks": checks, "streams": 16},
                }
            )
        )
        if not flag:
            with pytest.raises(ValueError):
                gate.proceed(src, tmp_path, tmp_path)
            assert not (tmp_path / "ok").exists()
        else:
            gate.proceed(src, tmp_path, tmp_path)
            assert (tmp_path / "ok").read_text() == "True"
